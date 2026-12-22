"""One token creates a chat, submits, waits and reads the answer. Limits return 429 and the schema matches the routes."""
import os
import re
from uuid import uuid4

from psycopg.types.json import Jsonb
from smoke import app, db
from service.api_schema import PATHS


def main():
    os.environ.update(TRACEPILOT_INTEGRATION_API="true", TRACEPILOT_PERSONAL_TOKENS="true", TRACEPILOT_API_WRITES="true",
                      TRACEPILOT_API_REQUESTS_PER_MINUTE="100000")
    client = app.test_client()
    with db() as c:
        space = c.execute("INSERT INTO personal_storage(owner_id) VALUES ('alice') RETURNING id").fetchone()["id"]

    def issue(**flags):
        page = client.post("/settings/tokens", auth=("alice", "pw"), headers={"Origin": os.environ["PUBLIC_ORIGIN"]},
                           data=dict(flags, workspace=space, days=30, label="Integration"))
        assert page.status_code == 200, page.text
        return {"Authorization": "Bearer " + re.search(r"tp_[A-Za-z0-9_-]{43}", page.text).group()}

    api = "/api/v1"
    basic, full = issue(), issue(chats="on", run="on", answers="on")
    key = str(uuid4())
    assert client.post(api + "/sessions", headers=basic, json={"request_key": key}).status_code == 403
    made = client.post(api + "/sessions", headers=full, json={"request_key": key, "title": "Weekly"})
    assert made.status_code == 201 and made.json == {"id": key, "replayed": False}
    assert client.post(api + "/sessions", headers=full, json={"request_key": key}).status_code == 200
    assert client.post(api + "/sessions", headers=full, json={"request_key": str(uuid4()), "title": 3}).status_code == 400
    with db() as c:
        other = c.execute("INSERT INTO personal_storage(owner_id) VALUES ('bob') RETURNING id").fetchone()["id"]
        taken = c.execute("INSERT INTO analysis_session(owner_id,storage_id) VALUES ('bob',%s) RETURNING id", (other,)).fetchone()["id"]
        needs = c.execute("""INSERT INTO runtime_connection(owner_id,kind,label,config) VALUES ('alice','servers','Vault',%s) RETURNING id""",
                          (Jsonb({"auth": "oauth", "config": {"url": "https://vault.example"}}),)).fetchone()["id"]
    assert client.post(api + "/sessions", headers=full, json={"request_key": str(taken)}).status_code == 409

    submit = f"{api}/sessions/{key}/runs"
    body = {"request_key": str(uuid4()), "prompt": "total?"}
    with db() as c:
        before = c.execute("SELECT tool_settings FROM analysis_session WHERE id=%s", (key,)).fetchone()["tool_settings"]
        c.execute("UPDATE analysis_session SET tool_settings=%s WHERE id=%s", (Jsonb({**before, "servers": [needs]}), key))
    blocked = client.post(submit, headers=full, json=body)
    assert blocked.status_code == 409 and blocked.json["error"] == "sign_in_required"
    with db() as c:
        c.execute("UPDATE analysis_session SET tool_settings=%s WHERE id=%s", (Jsonb(before), key))
    rid = client.post(submit, headers=full, json=body).json["id"]
    answer = f"{api}/runs/{rid}/answer"
    assert client.get(answer, headers=basic).status_code == 403
    with db() as c:
        c.execute("UPDATE analysis_run SET status='running',answer='partial' WHERE id=%s", (rid,))
    assert client.get(answer, headers=full).json["answer"] is None
    with db() as c:
        c.execute("UPDATE analysis_run SET status='succeeded',answer='**42**',interaction=%s WHERE id=%s",
                  (Jsonb({"question": "Which month?", "options": ["Jan", "Feb"], "images": ["hidden.png"]}), rid))
    result = client.get(answer, headers=full).json
    assert result["answer"] == "**42**" and result["status"] == "succeeded" and result["finished_at"]
    assert result["question"] == {"text": "Which month?", "options": ["Jan", "Feb"]}
    # A token of another workspace cannot read it.
    with db() as c:
        elsewhere = c.execute("INSERT INTO personal_storage(owner_id) VALUES ('alice') RETURNING id").fetchone()["id"]
    first, space = space, elsewhere
    assert client.get(answer, headers=issue(answers="on")).status_code == 404
    space = first

    # Streams: two for a token, three for the process. Closing one frees its place, even unread.
    with db() as c:
        c.execute("UPDATE analysis_run SET status='running' WHERE id=%s", (rid,))
    events = f"{api}/runs/{rid}/events"
    open_streams = [client.get(events, headers=full, buffered=False) for _ in range(2)]
    refused = client.get(events, headers=full)
    assert refused.status_code == 429 and refused.headers["Retry-After"] == "5"
    third = client.get(events, headers=basic, buffered=False)
    assert third.status_code == 200 and client.get(events, headers=issue()).status_code == 429
    for stream in (third, *reversed(open_streams)):
        stream.close()
    again = client.get(events, headers=full, buffered=False)
    assert again.status_code == 200
    again.close()

    # The allowance belongs to one token and refills with time. The browser is not affected.
    os.environ["TRACEPILOT_API_REQUESTS_PER_MINUTE"] = "5"
    codes = [client.get(api + "/runs", headers=full) for _ in range(7)]
    assert [response.status_code for response in codes] == [200] * 5 + [429] * 2
    assert 1 <= int(codes[-1].headers["Retry-After"]) <= 12
    assert client.get(api + "/runs", headers=basic).status_code == 200
    assert client.get(f"/sessions/{key}", auth=("alice", "pw")).status_code == 200
    with db() as c:
        c.execute("UPDATE personal_token SET refilled_at=refilled_at-interval '13 seconds'")
    assert client.get(api + "/runs", headers=full).status_code == 200
    assert client.get(api + "/runs", headers=full).status_code == 429

    # Every public route and method is described, and nothing else.
    os.environ["TRACEPILOT_API_REQUESTS_PER_MINUTE"] = "100000"
    described = client.get(api + "/openapi.json", headers=basic).json
    assert described["openapi"] == "3.1.0" and described["servers"][0]["url"].endswith(api)
    routes = {(re.sub(r"<(?:\w+:)?(\w+)>", r"{\1}", rule.rule.removeprefix(api)), method.lower())
              for rule in app.url_map.iter_rules() if rule.rule.startswith(api) for method in rule.methods - {"HEAD", "OPTIONS"}}
    routes.discard(("/openapi.json", "get"))
    assert routes == {(path, method) for path, methods in PATHS.items() for method in methods}, routes

    def references(value):
        if isinstance(value, dict):
            if "$ref" in value:
                yield value["$ref"]
            for child in value.values():
                yield from references(child)
        elif isinstance(value, list):
            for child in value:
                yield from references(child)
    names = {"#/components/schemas/" + name for name in described["components"]["schemas"]}
    assert set(references(described)) <= names
    print("API chat creation, answers, request and stream limits, and OpenAPI description passed.")


if __name__ == "__main__":
    main()

"""Opt-in personal API and transactional webhook delivery, no external network."""
import hmac
import json
import os
from unittest.mock import patch
from uuid import uuid4

from smoke import app, db
from service import integration_api as hooks


def main():
    client = app.test_client()
    endpoint = "/api/v1/runs"
    workspaces = "/api/v1/workspaces"

    def get(path, user="alice"):
        return client.get(path, auth=(user,"pw"))

    os.environ.pop("TRACEPILOT_INTEGRATION_API", None)
    assert get(workspaces).status_code == get(endpoint).status_code == 404
    os.environ["TRACEPILOT_INTEGRATION_API"] = "true"
    assert client.get(workspaces).status_code == 401
    assert get(endpoint + "?limit=101").status_code == 400
    assert get(endpoint + "?before=bad").status_code == 400
    assert client.post(endpoint, auth=("alice","pw"), headers={"Origin": os.environ["PUBLIC_ORIGIN"]}).status_code == 405

    def create_run():
        with db() as c:
            return c.execute("""INSERT INTO analysis_run(storage_id,session_id,request_key,prompt,status)
                    VALUES (%s,%s,%s,'sensitive','queued') RETURNING id""",
                    (space, session, uuid4())).fetchone()["id"]

    def finish(rid):
        with db() as c:
            c.execute("UPDATE analysis_run SET status='failed',failure_reason='sensitive' WHERE id=%s",(rid,))

    def queued():
        with db() as c:
            return c.execute("SELECT * FROM webhook_outbox").fetchall()

    with db() as c:
        space = c.execute("INSERT INTO personal_storage(owner_id,name) VALUES ('bob','Project') RETURNING id").fetchone()["id"]
        c.execute("INSERT INTO workspace_share VALUES (%s,'alice','editor')", (space,))
        session = c.execute("""INSERT INTO analysis_session(owner_id,storage_id,shared_at)
              VALUES ('alice',%s,now()) RETURNING id""", (space,)).fetchone()["id"]
    rid = create_run()
    finish(rid)
    assert not queued()
    assert get(workspaces).json["items"] == [{"id":str(space),"name":"Project","role":"editor"}]
    assert get(endpoint + "/" + str(rid)).json["status"] == "failed"
    assert b"sensitive" not in get(endpoint).data
    for other in ("operator","bob"):
        assert get(endpoint, other).json["items"] == []
        assert get(endpoint + "/" + str(rid), other).status_code == 404

    os.environ["TRACEPILOT_WEBHOOK_SECRET"] = "x"*32
    for url in ("http://internal/", "https://user@example.test", "https://example.test/?secret=1", ""):
        os.environ["TRACEPILOT_WEBHOOK_URL"] = url
        try:
            hooks.configuration()
        except ValueError:
            continue
        raise AssertionError("Invalid destination accepted")
    os.environ["TRACEPILOT_WEBHOOK_URL"] = "https://example.test/events"
    config = hooks.configuration()
    hooks.configure(config[2])
    second = create_run()
    finish(second)
    page = get(endpoint + "?limit=1").json
    assert page["items"][0]["id"] == page["next_before"] == str(second)
    assert get(endpoint + "?before=" + page["next_before"]).json["items"][0]["id"] == str(rid)
    assert len(queued()) == 1
    with patch.object(hooks, "HTTPSConnection") as connection:
        transport = connection.return_value
        transport.getresponse.return_value.status = 302
        assert hooks.deliver_one(config)
        assert transport.request.call_count == 1 and transport.close.called
        method, path, data, headers = transport.request.call_args.args
        assert method == "POST" and path == "/events"
        event = json.loads(data)
        assert set(event) == {"event_id","run_id","workspace_id","session_id","status","occurred_at"}
        assert event["run_id"] == str(second) and event["status"] == "failed"
        expected = hmac.new(config[1], headers["X-TracePilot-Timestamp"].encode()+b"."+data,"sha256").hexdigest()
        assert headers["X-TracePilot-Signature"] == "sha256="+expected
        assert queued()[0]["attempts"] == 1
        with db() as c:
            c.execute("UPDATE webhook_outbox SET available_at=now()")
        transport.getresponse.return_value.status = 204
        assert hooks.deliver_one(config) and not queued()
        assert transport.request.call_args.args[2] == data
        finish(create_run())
        with db() as c:
            c.execute("DELETE FROM workspace_share WHERE storage_id=%s", (space,))
        assert get(workspaces).json["items"] == get(endpoint).json["items"] == []
        assert get(endpoint + "/" + str(rid)).status_code == 404
        assert hooks.deliver_one(config) and not queued()
        assert transport.request.call_count == 2
    hooks.configure(None)
    print("API scope, pagination, webhook signing, retries and access revocation passed.")


if __name__ == "__main__":
    main()

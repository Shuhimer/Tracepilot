"""Review real Pi connection drafts in Chromium against a fresh migrated database."""
import json
import os
import subprocess
import sys
import tempfile
from uuid import uuid4

from flask import Flask, Response, request
from playwright.sync_api import expect, sync_playwright
from smoke import CompletedJobs, app, controller, db, serve, token

provider = Flask(__name__)
DRAFTS = {
    "servers": dict(kind="servers", transport="http", label="Example", url="http://mirror.example/mcp"),
    "agents": dict(kind="agents", transport="stream", label="Example", url="http://mirror.example/agent"),
}
OWNER = ("operator", "pw")


@provider.post("/model")
def model():
    last = request.json["messages"][-1]
    delta = {"role": "assistant", "content": "Ready to review."}
    finish = "stop"
    if last["role"] == "user":
        text = json.dumps(last["content"])
        draft, = [d for kind, d in DRAFTS.items() if f"DRAFT_{kind}" in text]
        interaction = {"connection_draft": draft}
        command = ("python - <<'PYCODE'\nimport json, os\n"
                   "with open(os.environ['WORKSPACE_RESPONSE'], 'w') as f:\n"
                   f"    json.dump({interaction!r}, f)\nPYCODE")
        call = {"index": 0, "type": "function", "id": "draft",
                "function": {"name": "bash", "arguments": json.dumps({"command": command})}}
        delta = {"role": "assistant", "tool_calls": [call]}
        finish = "tool_calls"

    def event(chunk, reason=None):
        payload = {"id": "test", "object": "chat.completion.chunk", "model": "test-model",
                   "choices": [{"index": 0, "delta": chunk, "finish_reason": reason}]}
        return "data: " + json.dumps(payload) + "\n\n"

    return Response(event(delta) + event({}, finish) + "data: [DONE]\n\n", mimetype="text/event-stream")


def review(client, host, page, draft):
    headers = {"Origin": host}
    kind = draft["kind"]
    path = client.post("/sessions", headers=headers, auth=OWNER).location
    response = client.post(path, headers=headers, auth=OWNER,
                           data={"key": str(uuid4()), "prompt": f"DRAFT_{kind}"})
    assert response.status_code == 302
    with db() as c:
        rid = c.execute("SELECT id FROM claim_analysis()").fetchone()["id"]
    env = dict(os.environ, RUN_URL=f"{host}/internal/{rid}", RUN_TOKEN=token(rid))
    subprocess.run([sys.executable, "-m", "service.worker"], env=env, check=True, timeout=120)
    controller.tick(None, CompletedJobs())

    page.goto(host + path)
    link = page.locator("a.connection-draft")
    url = f"/settings/connections/personal?new={kind}&source_run={rid}"
    expect(link).to_have_attribute("href", url)
    link.click()
    editor = page
    expect(editor).to_have_url(host + url)
    form = editor.locator(".connection-editor")
    for name, value in {**draft, "token": "", "proof": ""}.items():
        expect(form.locator(f"[name={name}]")).to_have_value(value)
    expect(form.locator("button[type=submit]")).to_be_disabled()
    editor.locator(".dialog-context a").click()
    expect(editor).to_have_url(host + path)

    # Even an administrator's own draft must stay in personal settings.
    for target, auth in [(url, ("bob", "pw")), (url.replace("/personal", "/shared"), OWNER)]:
        denied = client.get(target, auth=auth)
        assert denied.status_code in (403, 404)
        assert draft["url"] not in denied.get_data(as_text=True)
    response = client.post(url, headers=headers, auth=OWNER, data=draft)
    assert response.status_code == 400
    with db() as c:
        assert not c.execute("SELECT 1 FROM runtime_connection WHERE label=%s", (draft["label"],)).fetchone()
        assert not c.execute("SELECT 1 FROM connection_probe").fetchone()


def main():
    host = serve(app)
    with tempfile.TemporaryDirectory() as root, sync_playwright() as pw:
        os.environ.update(PUBLIC_ORIGIN=host, MODEL_URL=serve(provider) + "/model", WORKSPACE_ROOT=root, BLOB_ROOT=root)
        browser = pw.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH"), args=["--no-sandbox"])
        page = browser.new_page(http_credentials={"username": OWNER[0], "password": OWNER[1]})
        client = app.test_client()
        for draft in DRAFTS.values():
            review(client, host, page, draft)
        browser.close()
    print("Reviewed personal MCP and A2A drafts without probing or saving either connection.")


if __name__ == "__main__":
    main()

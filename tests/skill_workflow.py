"""Exercise skill creation, review, and invocation with the real pi CLI and a local model fixture."""
import json
import os
import subprocess
import sys
import tempfile
from uuid import uuid4

from flask import Flask, Response, request
from smoke import app, controller, CompletedJobs, db, serve, token

provider = Flask(__name__)
draft = {"name": "sales-review", "description": "Review a sales table.", "body": "Check currency before aggregating revenue."}


@provider.post("/model")
def model():
    messages = request.json["messages"]
    last = messages[-1]
    delta = {"role": "assistant", "content": "Done"}
    finish = "stop"
    if last["role"] == "user":
        text = json.dumps(last["content"], ensure_ascii=False)
        if "CREATE_FIXTURE" in text:
            # Explicit invocation should load the actual creator instructions.
            assert "WORKSPACE_RESPONSE" in text and "skill_draft" in text
            command = "python - <<'PYCODE'\nimport json, os\nwith open(os.environ['WORKSPACE_RESPONSE'], 'w') as f:\n    json.dump(" + repr({"skill_draft": draft}) + ", f)\nPYCODE"
            delta = {"role": "assistant", "tool_calls": [{"index": 0, "type": "function", "id": "draft",
                     "function": {"name": "bash", "arguments": json.dumps({"command": command})}}]}
            finish = "tool_calls"
        else:
            assert "RUN_FIXTURE" in text and draft["body"] in text
            delta["content"] = "Invoked the saved skill"
    def event(chunk, reason=None):
        payload = {"id": "test", "object": "chat.completion.chunk", "model": "test-model",
                   "choices": [{"index": 0, "delta": chunk, "finish_reason": reason}]}
        return "data: " + json.dumps(payload) + "\n\n"
    return Response(event(delta) + event({}, finish) + "data: [DONE]\n\n", mimetype="text/event-stream")


def main():
    host = serve(app)
    os.environ["MODEL_URL"] = serve(provider) + "/model"
    client = app.test_client()
    headers = {"Origin": "https://test", "Authorization": "Basic YWxpY2U6cHc="}
    path = client.post("/sessions", headers=headers, data={"skills_selection": "1", "skills": "skill-creator"}).location

    def run(prompt):
        response = client.post(path, headers=headers, data={"key": str(uuid4()), "prompt": prompt})
        assert response.status_code == 302
        with db() as c:
            rid = c.execute("SELECT id FROM claim_analysis()").fetchone()["id"]
        env = dict(os.environ, RUN_URL=f"{host}/internal/{rid}", RUN_TOKEN=token(rid))
        subprocess.run([sys.executable, "-m", "service.worker"], env=env, check=True, timeout=120)
        controller.tick(None, CompletedJobs())
        return client.get(path, headers=headers).get_data(as_text=True)

    with tempfile.TemporaryDirectory() as root:
        os.environ.update(WORKSPACE_ROOT=root, BLOB_ROOT=root)
        page = run("/skill:skill-creator CREATE_FIXTURE")
        assert 'class="skill-draft"' in page and draft["body"] in page
        assert draft["name"] not in client.get("/settings/skills", headers=headers).get_data(as_text=True)
        saved = client.post("/settings/skills", headers=headers,
                            data={"action": "save", "draft": "1", "source_session": path.split("/")[-1], **draft})
        assert saved.location == path
        assert "Invoked the saved skill" in run("/skill:sales-review RUN_FIXTURE")
    print("Created a pi skill draft, confirmed it in the source chat, and invoked the saved skill.")


if __name__ == "__main__":
    main()

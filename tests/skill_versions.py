"""Skill versions, project defaults, supporting files, review feedback and trials, with a real Pi worker."""
from io import BytesIO
import json
import os
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4
import zipfile

from werkzeug.security import generate_password_hash
from pi_recovery import FinishedJob, Response, app, controller, db, local_server, model_stream, provider, request, token
from service import site_identity

received = []


@provider.post("/skills")
def skill_model():
    body = request.get_json()
    received.append(body)
    messages = json.dumps(body["messages"])
    skill = re.search(r"([^\s<>\"]+/skills/vat-check/SKILL\.md)", messages)
    tools = [m for m in body["messages"] if m["role"] == "tool"]
    if skill and not tools:
        folder = skill[1].rsplit("/", 1)[0]
        call = {"index": 0, "id": "c1", "type": "function", "function": {"name": "bash", "arguments": json.dumps(
            {"command": f"cat {skill[1]} && python {folder}/scripts/vat.py && cat {folder}/form.md && echo result > out.txt"})}}
        def stream():
            for delta, reason in (({"role": "assistant", "tool_calls": [call]}, None), ({}, "tool_calls")):
                yield "data: " + json.dumps({"id": "x", "model": "m", "object": "chat.completion.chunk",
                    "choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}) + "\n\n"
            yield "data: [DONE]\n\n"
        return Response(stream(), mimetype="text/event-stream")
    return model_stream("used: " + json.dumps(tools[-1]["content"], ensure_ascii=False) if tools else "plain answer")


def main():
    from service import app as web
    hashed = generate_password_hash("fixture")
    accounts = {name: hashed for name in ("recovery", "mina", "admin")}
    web.identity_provider, app.extensions["tp_directory"], _ = site_identity.load_site_providers({"USERS_JSON": json.dumps(accounts)})
    web.administrators = frozenset({"admin"})
    client = app.test_client()

    def post(url, actor="recovery", **data):
        return client.post(url, data=data, auth=(actor, "fixture"), headers={"Origin": "https://test"})

    def page(url, actor="recovery"):
        response = client.get(url, auth=(actor, "fixture"))
        assert response.status_code == 200, (url, response.status_code)
        return response.text

    def work(host):
        with db() as c:
            rid = c.execute("SELECT id FROM claim_analysis()").fetchone()["id"]
        with TemporaryDirectory() as folder:
            done = subprocess.run([sys.executable, "-m", "service.worker"], timeout=60, capture_output=True, text=True,
                env={**os.environ, "WORKSPACE_ROOT": folder, "RUN_URL": f"{host}/internal/{rid}", "RUN_TOKEN": token(rid)})
        assert done.returncode == 0, done.stderr
        controller.reconcile(None, FinishedJob("Complete"), rid)
        return rid

    def release_id(state="pending"):
        with db() as c:
            return str(c.execute("SELECT id FROM skill_release WHERE state=%s ORDER BY requested_at DESC LIMIT 1", (state,)).fetchone()["id"])

    skills, library, admin = "/settings/skills", "/settings/library", "/admin/skills"
    archive = BytesIO()
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("vat/scripts/vat.py", "print('vat', 110 - 100)\n")
        bundle.writestr("vat/form.md", "# 부가세 서식\n")
    base = dict(action="save", name="vat-check", title="부가세 검산", description="Check VAT", body="Run scripts/vat.py")

    # Unsafe or unsupported attachments are refused.
    def attach(name, data):
        return post(skills, **base, files=(BytesIO(data), name))
    for name, data in (("run.exe", b"MZ"), ("data.png", b"\x7fELF"), ("SKILL.md", b"x"), ("bad.txt", b"\xff\xfe"),
                       ("broken.zip", b"PK"), ("big.txt", b"a" * (1024 * 1024 + 1))):
        assert attach(name, data).status_code == 400, name
    for path in ("../up.txt", "/abs.txt", "a/.hidden", "a\\b.txt", "a/b/c/d/e.txt"):
        bad = BytesIO()
        with zipfile.ZipFile(bad, "w") as target:
            target.writestr(path, "x")
            target.writestr("other.txt", "x")
        assert attach("x.zip", bad.getvalue()).status_code == 400, path
    bomb = BytesIO()
    with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as target:
        target.writestr("zeros.txt", "0" * 20_000_000)
    assert attach("bomb.zip", bomb.getvalue()).status_code == 400
    assert attach("vat.zip", archive.getvalue()).status_code == 302
    text = page(skills)
    assert "부가세 검산" in text and "scripts/vat.py" in text and "form.md" in text
    link = re.search(r"/settings/skills/files/[0-9a-f]+/scripts/vat\.py", text)[0]
    assert client.get(link, auth=("recovery", "fixture")).headers["Content-Disposition"].startswith("attachment")
    assert client.get(link, auth=("mina", "fixture")).status_code == 404

    with TemporaryDirectory() as blobs, local_server(provider) as mock, local_server(app) as host:
        os.environ.update(BLOB_ROOT=blobs, MODEL_URL=mock + "/skills")
        space = post("/storage", name="Tax").location.split("/")[-1]
        assert post(f"/storage/{space}/sharing", member="mina", role="editor").status_code == 302

        # Trial: the same request with and without the skill, without touching the files.
        trial = post(f"{skills}/vat-check/trial", storage=space, prompt="Check the tax").location
        assert "http-equiv" in page(trial)
        work(host), work(host)
        text = page(trial)
        assert "plain answer" in text and "vat 10" in text and "부가세 서식" in text and "did not open" not in text
        with db() as c:
            assert c.execute("SELECT count(*) AS n FROM workspace_file").fetchone()["n"] == 0
            assert c.execute("SELECT count(*) AS n FROM held_change WHERE path='out.txt'").fetchone()["n"] == 1
        assert client.get(trial, auth=("mina", "fixture")).status_code == 404
        tid = trial.split("/")[-1]

        # The reviewer sees every file and the trial. Rejections carry a reason to the author.
        assert post(library, action="propose", name="vat-check", note="first", trial=tid).status_code == 303
        text = page(admin, "admin")
        assert "vat&#39;, 110 - 100" in text and "plain answer" in text and "first" in text
        assert post(admin, "admin", release=release_id(), action="reject").status_code == 400
        assert post(admin, "admin", release=release_id(), action="reject", reason="Add a source").status_code == 303
        assert client.get("/notifications/unread", auth=("recovery", "fixture")).json["unread"] == 3
        assert "Add a source" in page("/notifications") and "Add a source" in page(library)
        assert client.get("/notifications/unread", auth=("recovery", "fixture")).json["unread"] == 2

        assert post(library, action="propose", name="vat-check").status_code == 303
        first = release_id()
        assert post(admin, "admin", release=first, action="approve").status_code == 303
        assert post(library, "mina", action="install", release=first).status_code == 303
        assert "Library version 1" in page(skills, "mina")

        # A project version reaches a member who configured nothing.
        with db() as c:
            c.execute("DELETE FROM personal_skill WHERE owner_id='mina'")
        team = f"/storage/{space}/team"
        assert post(team, "mina", action="pin", id=first).status_code == 403
        assert post(team, action="pin", id=first).status_code == 303
        chat = post("/sessions", "mina", storage=space, key=str(uuid4()), prompt="Check the tax").location
        rid = work(host)
        assert "vat 10" in page(chat, "mina")
        details = page(f"/runs/{rid}/files", "mina")
        assert "부가세 검산 version 1 · Used" in details
        assert "Project version 1" in page(chat, "mina")
        off = post("/sessions", "mina", storage=space, key=str(uuid4()), prompt="No skill", skills_selection="explicit").location
        work(host)
        assert "plain answer" in page(off, "mina")
        assert "Used in 1 runs by 1 people" in page(library, "mina")

        # A second version: copies are compared before updating, and projects stay on their version.
        assert post(library, "mina", action="install", release=first).status_code == 303
        with db() as c:
            c.execute("UPDATE personal_skill SET body='Run scripts/vat.py twice' WHERE owner_id='recovery'")
        assert post(library, action="propose", name="vat-check", trial=tid).status_code == 409
        assert post(library, action="propose", name="vat-check", note="twice").status_code == 303
        second = release_id()
        assert "+Run scripts/vat.py twice" in page(admin, "admin")
        assert post(admin, "admin", release=second, action="approve").status_code == 303
        text = page(skills, "mina")
        assert "Version 2 is available" in text and "+Run scripts/vat.py twice" in text and "You edited" not in text
        digest = re.search(r'name="digest" value="([0-9a-f]+)"', text)[1]
        with db() as c:
            c.execute("UPDATE personal_skill SET description='Mine' WHERE owner_id='mina'")
        assert post(skills, "mina", action="update", name="vat-check", release=second, digest=digest).status_code == 409
        text = page(skills, "mina")
        assert "You edited your copy" in text
        digest = re.search(r'name="digest" value="([0-9a-f]+)"', text)[1]
        assert post(skills, "mina", action="update", name="vat-check", release=second, digest=digest).status_code == 302
        assert "Library version 2" in page(skills, "mina")
        with db() as c:
            def snapshot():
                return {s["name"]: s for s in c.execute("SELECT * FROM account_skills('mina',%s)", (space,))}["vat-check"]
            assert snapshot()["version"] == 1 and snapshot()["project"]
        assert "Version 2 is available" in page(team)
        assert post(team, action="pin", id=second).status_code == 303
        with db() as c:
            assert {s["name"]: s for s in c.execute("SELECT * FROM account_skills('mina',%s)", (space,))}["vat-check"]["version"] == 2
            assert c.execute("SELECT count(*) AS n FROM project_skill").fetchone()["n"] == 1
            assert c.execute("SELECT count(*) AS n FROM workspace_audit WHERE action='project_skill_set'").fetchone()["n"] == 2
        assert "Version history" in page(library, "mina")

        # A withdrawn version stops applying at once.
        assert post(admin, "admin", release=second, action="withdraw", reason="Wrong rate").status_code == 303
        with db() as c:
            assert not {s["name"]: s for s in c.execute("SELECT * FROM account_skills('mina',%s)", (space,))}["vat-check"]["project"]
        assert "Wrong rate" in page(library)
        # A worker can read only the files of its own run.
        assert client.get(f"/internal/{rid}/skill-files/{'0' * 64}", headers={"Authorization": "Bearer " + token(rid)}).status_code == 404
    print("Skill versions, project defaults, files, review feedback, trials and usage passed.")


if __name__ == "__main__":
    main()

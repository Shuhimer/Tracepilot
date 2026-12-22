"""An analysis with a real Pi worker that uses Git in a workspace connected to a repository."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

from flask import Response, request

from pi_recovery import FinishedJob, app, controller, db, local_server, model_stream, provider, token
from service import blobs, git_http, git_runtime

observed = []
COMMAND = """set -e
cat repo/totals.py
cd repo
git log --format='LOG %s'
git switch -qc fix
echo 'print(2)' > totals.py
echo '# New' > notes.md
git commit -qam 'Fix totals' && git add notes.md && git commit -qm 'Add notes'
git push origin HEAD 2>&1
git clone -q git@github.com:team/sales.git ../copy
ls -A ../copy"""


@provider.post("/git")
def git_model():
    body = request.get_json()
    observed.append(body)
    if len(observed) > 1:
        return model_stream("The proposal waits for approval.")
    call = {"index": 0, "id": "call1", "type": "function", "function": {"name": "bash", "arguments": json.dumps({"command": COMMAND})}}

    def stream():
        for index, delta in enumerate(({"role": "assistant", "tool_calls": [call]}, {})):
            yield "data: " + json.dumps({"id": "x", "model": "m", "object": "chat.completion.chunk",
                "choices": [{"index": 0, "delta": delta, "finish_reason": "tool_calls" if index else None}]}) + "\n\n"
        yield "data: [DONE]\n\n"
    return Response(stream(), mimetype="text/event-stream")


def main():
    client, auth = app.test_client(), ("recovery", "fixture")

    def post(url, **data):
        return client.post(url, data=data, auth=auth, headers={"Origin": "https://test"})
    with TemporaryDirectory() as folder, local_server(provider) as mock, local_server(app) as host:
        folder = Path(folder)
        os.environ.update(BLOB_ROOT=str(folder / "blobs"), MODEL_URL=mock + "/git", TRACEPILOT_GIT_CONNECTIONS="true",
                          NO_PROXY="127.0.0.1", no_proxy="127.0.0.1")
        (folder / "blobs").mkdir()
        home, root = folder / "home", folder / "existing"
        home.mkdir()
        (root / "repo").mkdir(parents=True)
        marker = root / "repo/.git"
        marker.write_text("gitdir: ../other")
        assert not git_runtime.mount(home, root, os.environ.copy(), {"branch": "main", "urls": []}, host)
        assert marker.read_text() == "gitdir: ../other"
        work = folder / "work"

        def git(*args):
            return subprocess.check_output(["git", "-c", "user.name=Test", "-c", "user.email=test@example.org", *args], cwd=work, text=True).strip()
        work.mkdir()
        git("init", "-q", "-b", "main")
        for name, content in (("totals.py", "print(1)\n"), ("README.md", "# Sales\n"), ("docs/guide.md", "guide\n")):
            (work / name).parent.mkdir(exist_ok=True)
            (work / name).write_text(content)
        git("add", ".")
        git("commit", "-qm", "First version")
        git("bundle", "create", "-q", str(folder / "bundle"), "refs/heads/main")
        space, bundle = post("/storage", name="Git").location.split("/")[-1], uuid4()
        with (folder / "bundle").open("rb") as source:
            blobs.put(space, bundle, source)
        with db() as c:
            c.execute("""INSERT INTO git_connection(storage_id,host,repository,created_by,public_key,sealed_key,writable,current_branch,revision,bundle)
                VALUES (%s,'github.com','team/sales','recovery','public','SEALED',true,'main',%s,%s)""", (space, git("rev-parse", "HEAD"), bundle))
            c.execute("""INSERT INTO workspace_blob_name(storage_id,blob,path)
                SELECT %s,gen_random_uuid(),'repo/deleted-' || n FROM generate_series(1,1001) n""", (space,))
            assert set(git_http.describe(c, space)["deleted"]) == {f"deleted-{n}" for n in range(1, 1002)}
        assert post("/sessions", storage=space, key=str(uuid4()), prompt="Fix the totals").status_code == 302
        with db() as c:
            rid = c.execute("SELECT id FROM claim_analysis()").fetchone()["id"]
        (folder / "root").mkdir()
        done = subprocess.run([sys.executable, "-m", "service.worker"], timeout=90, capture_output=True, text=True, env={
            **os.environ, "WORKSPACE_ROOT": str(folder / "root"), "RUN_URL": f"{host}/internal/{rid}", "RUN_TOKEN": token(rid)})
        assert done.returncode == 0, done.stderr
        controller.reconcile(None, FinishedJob("Complete"), rid)
        said = json.dumps(observed[1]["messages"])
        system = json.dumps(observed[0]["messages"][0])
        assert "github.com/team/sales, branch main" in system and "SEALED" not in system + said
        assert "LOG First version" in said and "print(1)" in said and "Change proposal created: Add notes" in said and "README.md" in said, said[-3000:]
        with db() as c:
            assert c.execute("SELECT status FROM analysis_run WHERE id=%s", (rid,)).fetchone()["status"] == "succeeded"
            # Only the work of the run is saved: no repository data and no untouched files of repo/.
            files = {row["path"] for row in c.execute("SELECT path FROM workspace_file WHERE storage_id=%s", (space,))}
            proposal = c.execute("SELECT * FROM git_proposal").fetchone()
            changed = {row["path"]: row["action"] for row in c.execute("SELECT path,action FROM git_proposal_file")}
            folders = [row["path"] for row in c.execute("SELECT path FROM workspace_folder WHERE storage_id=%s", (space,))]
        assert files == {"repo/totals.py", "repo/notes.md", "copy/totals.py", "copy/README.md", "copy/docs/guide.md"}, files
        assert not [name for name in folders if ".git" in name or name == "repo/docs"], folders
        assert (proposal["title"], proposal["state"], proposal["author"]) == ("Add notes", "pending", "recovery")
        assert changed == {"repo/totals.py": "updated", "repo/notes.md": "created"}
    print("Git commands, a pushed proposal and the saved files of a Pi run passed.")


if __name__ == "__main__":
    main()

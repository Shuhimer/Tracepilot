"""Connect a workspace to a repository on a real SSH server with the key pair made for it, and use Git in a run."""
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import socket
from subprocess import DEVNULL, Popen, check_output, run
import sys
from tempfile import TemporaryDirectory
import time
from threading import Thread
from unittest.mock import patch
from uuid import uuid4

from werkzeug.security import generate_password_hash
from werkzeug.serving import make_server

USERS = ("alice", "bob", "carol", "dave", "operator")
os.environ.update(USERS_JSON=json.dumps({user: generate_password_hash("pw") for user in USERS}), ADMIN_USERS_JSON='["operator"]',
                  WORKER_SECRET=uuid4().hex, PUBLIC_ORIGIN="https://test", MODEL_ID="test-model", MODEL_KEY="test", MODEL_URL="http://localhost/unused")
from service.app import app, db
from service import git_connections, git_runtime, git_sender, git_sync
from service.db import token

SERVE = """#!{python}
# Only what the key may do. $1 is read or write, like a deploy key.
import os, re, sys
log = open({log!r}, "a")
command = os.environ.get("SSH_ORIGINAL_COMMAND", "")
log.write(sys.argv[1] + " " + command + "\\n")
found = re.fullmatch(r"(git-upload-pack|git-receive-pack) '/?team/sales\\.git'", command)
if not found:
    sys.exit("ERROR: Repository not found.")
if found[1] == "git-receive-pack" and sys.argv[1] != "write":
    sys.exit("ERROR: The key you are authenticating with has been marked as read only.")
os.execvp("git", ["git", "-c", "safe.directory=*", found[1].removeprefix("git-"), {repo!r}])
"""


class Server:
    """sshd that accepts registered keys for user git. Without root, the test needs sudo for the user."""

    def __init__(self, folder, repo):
        self.folder, self.keys, self.sudo = folder, folder / "authorized_keys", [] if os.geteuid() == 0 else ["sudo", "-n"]
        try:
            pwd.getpwnam("git")
        except KeyError:
            run([*self.sudo, "useradd", "-m", "-p", "*", "-s", "/bin/sh", "git"], check=True)
        run([*self.sudo, "mkdir", "-p", "/run/sshd"], check=True)
        for path in (folder.parent, folder):
            path.chmod(0o755)
        script = folder / "serve"
        self.log = folder / "log"
        self.log.touch()
        self.log.chmod(0o666)
        script.write_text(SERVE.format(python=shutil.which("python3", path="/usr/bin"), log=str(self.log), repo=str(repo)))
        script.chmod(0o755)
        self.script = script
        run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(folder / "host")], check=True)
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            self.port = free.getsockname()[1]
        self.register()
        (folder / "sshd_config").write_text(f"""Port {self.port}
ListenAddress 127.0.0.1
HostKey {folder}/host
AuthorizedKeysFile {self.keys}
StrictModes no
UsePAM no
PasswordAuthentication no
PidFile none
""")
        run([*self.sudo, "chown", "-R", "git", str(repo)], check=True)
        run([*self.sudo, "chmod", "-R", "a+rwX", str(repo)], check=True)
        self.process = Popen([*self.sudo, shutil.which("sshd", path="/usr/sbin:/usr/bin"), "-D", "-f", str(folder / "sshd_config")], stderr=DEVNULL)
        for _ in range(100):
            with socket.socket() as probe:
                if probe.connect_ex(("127.0.0.1", self.port)) == 0:
                    break
            time.sleep(.05)

    def register(self, *keys):
        self.keys.write_text("".join(f'restrict,command="{self.script} {mode}" {key}\n' for key, mode in keys))
        self.keys.chmod(0o644)

    def known_host(self):
        kind, key = (self.folder / "host.pub").read_text().split()[:2]
        return f"[127.0.0.1]:{self.port} {kind} {key}"

    def stop(self):
        if self.sudo:
            run([*self.sudo, "kill", str(self.process.pid)])
        else:
            self.process.terminate()
        self.process.wait(20)


def parsing():
    accepted = {"git@github.com:team/sales.git": ("github.com", "team/sales"), "https://github.com/team/sales": ("github.com", "team/sales"),
                "https://GitHub.com/team/sales.git/": ("github.com", "team/sales"), " team/sales ": ("github.com", "team/sales"),
                "ssh://git@github.com/team/a.b.git": ("github.com", "team/a.b"), "ssh://git@ssh.github.com:443/team/sales.git": ("[ssh.github.com]:443", "team/sales")}
    for value, expected in accepted.items():
        assert git_connections.parse(value) == expected, value
    for value in ("", "team", "git@evil.example:team/sales.git", "https://user:secret@github.com/team/sales", "file:///etc/passwd", "git@github.com:../x",
                  "git@github.com:team/..", "ssh://root@github.com/team/x", "http://github.com/team/x", "git@github.com:-x/y", "ssh://git@github.com:22222/a/b",
                  "ssh://git@github.com:x/a/b", "team/sales;id", "team/sa les", "https://github.com/team/sales?x=1", "https://github.com/a/b/c", "ssh://-oProxyCommand=x/a/b"):
        try:
            raise AssertionError((value, git_connections.parse(value)))
        except ValueError:
            pass
    assert git_connections.web_host("[ssh.github.com]:443") == "github.com"


def main():
    parsing()
    client = app.test_client()

    def post(path, data, user="alice"):
        return client.post(path, headers={"Origin": os.environ["PUBLIC_ORIGIN"]}, data=data, auth=(user, "pw"))

    def get(path, user="alice"):
        return client.get(path, auth=(user, "pw"))
    root = post("/storage", {"name": "Sales"}).location
    sid, page = root.split("/")[-1], root + "/git/connection"
    for member, role in (("bob", "admin"), ("carol", "editor"), ("dave", "viewer")):
        assert post(root + "/sharing", {"member": member, "role": role}).status_code == 302
    assert get(page).status_code == 404 and "/git" not in get(root).text
    os.environ.update(TRACEPILOT_GIT_CONNECTIONS="true", TRACEPILOT_GIT_KEY_SECRET="k" * 40, NO_PROXY="127.0.0.1", no_proxy="127.0.0.1")
    # The user of sshd has to reach it.
    with TemporaryDirectory(dir="/tmp") as temp:
        temp = Path(temp)
        work, bare = temp / "work", temp / "sales.git"

        def git(*args, cwd=work, **options):
            return check_output(["git", *args], cwd=cwd, env=dict(os.environ, GIT_CONFIG_GLOBAL=str(temp / "config")), **options).decode().strip()
        (temp / "config").write_text("[user]\nname = Test\nemail = test@example.org\n[safe]\ndirectory = *\n")
        work.mkdir()
        git("init", "-q", "-b", "trunk")
        for name, content in (("README.md", "# Sales\n"), ("src/total.py", "print(1)\n"), ("src/old.py", "old\n"), ("docs/분석 자료.md", "text\n")):
            (work / name).parent.mkdir(exist_ok=True)
            (work / name).write_text(content)
        git("add", ".")
        git("commit", "-qm", "base")
        git("branch", "secret")
        git("clone", "-q", "--bare", str(work), str(bare))
        # Two users write to it: this one and the one of sshd.
        git("--git-dir", str(bare), "config", "core.sharedRepository", "0777")
        (temp / "ssh").mkdir()
        server = Server(temp / "ssh", bare)
        try:
            os.environ["TRACEPILOT_GIT_KNOWN_HOSTS"] = server.known_host()
            address = f"ssh://git@127.0.0.1:{server.port}/team/sales.git"

            def row():
                with db() as c:
                    return c.execute("SELECT *,next_at<=now() AS due FROM git_connection").fetchone()

            def act(action, user="alice", **data):
                return post(page, {"action": action, "id": str((row() or {"id": ""})["id"]), **data}, user)

            def sync():
                assert git_sync.sync_one() is not None
                return row()

            # Only the owner connects. Others neither see the page before nor can change it.
            for user, status in (("bob", 404), ("carol", 404), ("dave", 404), ("operator", 404)):
                assert get(page, user).status_code == status
            assert post(page, {"action": "connect", "repository": address}, "bob").status_code == 403
            assert post(page, {"action": "connect", "repository": address}, "dave").status_code == 404
            assert act("connect", repository="git@evil.example:team/sales.git").status_code == 400
            for branch in ("-x", "a..b", "a b", "x.lock", "/x"):
                assert act("connect", repository=address, branch=branch).status_code == 400
            assert page in get(root).text and page not in get(root, "bob").text
            assert act("connect", repository=address).status_code == 303

            # The separate process makes the key. The web page shows its public half only.
            assert "Creating a key pair" in get(page).text and row()["public_key"] is None
            secret = os.environ.pop("TRACEPILOT_GIT_KEY_SECRET")
            assert git_sync.sync_one() is None and row()["public_key"] is None
            os.environ["TRACEPILOT_GIT_KEY_SECRET"] = secret
            first = sync()
            assert first["public_key"].startswith("ssh-ed25519 ") and first["next_at"] is None and git_sync.sync_one() is None
            shown = get(page).text
            assert first["public_key"] in shown and "/settings/keys/new" in shown
            assert first["sealed_key"] not in shown and first["public_key"] not in get(page, "bob").text and "PRIVATE" not in shown
            assert "PRIVATE" not in first["sealed_key"]
            with patch.dict(os.environ, TRACEPILOT_GIT_KEY_SECRET="other" * 10):
                try:
                    git_sync.cipher(first).decrypt(first["sealed_key"].encode())
                    raise AssertionError("Opened with another secret")
                except Exception as error:
                    assert type(error).__name__ == "InvalidToken"
            # Before the key is registered, and with a server that presents another key.
            assert act("check").status_code == 303 and "Checking the connection" in get(page).text
            assert sync()["problem"] == "access" and row()["next_at"] is None and "did not accept the key" in get(page).text
            # Editors are told that the connection is not ready instead of an error.
            assert get(root + "/git").status_code == 303 and get(root + "/changes").status_code == 404
            key = first["public_key"]
            server.register((key, "read"))
            wrong = f"[127.0.0.1]:{server.port} " + git_connections.GITHUB_KEYS.splitlines()[0].strip()
            with patch.dict(os.environ, TRACEPILOT_GIT_KNOWN_HOSTS=wrong):
                act("check")
                assert sync()["problem"] == "host"

            # A read-only key gives the files of the default branch to every editor.
            act("check")
            ready = sync()
            assert (ready["problem"], ready["current_branch"], ready["writable"], ready["requested"]) == (None, "trunk", False, False), ready
            assert ready["revision"] == git("rev-parse", "HEAD") and not ready["due"]
            files = get(root + "/git", "carol")
            assert "src/total.py" in files.text and get(root + "/git", "dave").status_code == 404
            assert f"{root}/git" in get(root, "carol").text
            assert "Read only" in get(page, "carol").text and 'value="connect"' not in get(page, "carol").text
            assert "can only read the repository" in get(root + "/changes").text
            assert post(root + "/git", {"revision": ready["revision"], "path": ["repo/src/total.py", "repo/src/old.py"]}).status_code == 303
            # The stored copy is not offered for cleanup.
            assert str(ready["bundle"]) not in get(root + "/cleanup").text and str(ready["bundle"]) in app.view_functions["files.cleanup_storage"].__globals__["referenced_blobs"](db().__enter__(), sid)
            local = Path(git_connections.mirror(sid))
            assert git("--git-dir", str(local), "for-each-ref", "--format=%(refname)") == "refs/heads/trunk"

            # New commits arrive with the next look, and the previous copy is removed.
            (work / "src/total.py").write_text("print(2)\n")
            git("commit", "-qam", "second")
            git("push", "-q", str(bare), "trunk")
            assert git_sync.sync_one() is None
            with db() as c:
                c.execute("UPDATE git_connection SET next_at=now()")
            newer = sync()
            assert newer["revision"] == git("rev-parse", "HEAD") and newer["bundle"] != ready["bundle"]
            from service import blobs
            assert {str(item[0]) for item in blobs.inventory(sid)} & {str(ready["bundle"]), str(newer["bundle"])} == {str(newer["bundle"])}
            # Nothing is copied again without a change. A copy that got lost comes back when the owner checks.
            with db() as c:
                c.execute("UPDATE git_connection SET next_at=now()")
            assert sync()["bundle"] == newer["bundle"]
            blobs.remove(sid, newer["bundle"])
            act("check")
            again = sync()
            assert again["bundle"] != newer["bundle"] and git_connections.mirror(sid)
            # A missing branch and an oversized one keep the last files.
            act("connect", repository=address, branch="nope")
            assert row()["public_key"] == key and sync()["problem"] == "branch" and get(root + "/git").status_code == 200
            assert "stay available" in get(page).text
            act("connect", repository=address)
            (work / "large.bin").write_bytes(os.urandom(3_000_000))
            git("add", ".")
            git("commit", "-qm", "large")
            git("push", "-q", str(bare), "trunk")
            shutil.rmtree(git_connections.folder() / f"sync-{row()['id']}")
            with patch.object(git_sync, "MAX_BYTES", 1024**2):
                assert sync()["problem"] == "size"
            git("reset", "-q", "--hard", "HEAD~1")
            git("push", "-qf", str(bare), "trunk")

            # Write access is found without changing the repository, then approved proposals leave with the same key.
            server.register((key, "write"))
            before = git("--git-dir", str(bare), "for-each-ref")
            act("check")
            assert sync()["writable"] and git("--git-dir", str(bare), "for-each-ref") == before
            base = row()["revision"]
            assert post(root + "/files", {"file": (BytesIO(b"print(3)\n"), "repo/src/new.py")}).status_code == 302

            def proposal():
                with db() as c:
                    return c.execute("SELECT * FROM git_proposal ORDER BY created_at DESC LIMIT 1").fetchone()

            def offered(name):
                return re.search(rf'name="change" value="([^"]+:repo/{re.escape(name)})"', get(root + "/changes").text)[1]
            assert post(root + "/changes", {"action": "propose", "revision": base, "title": "New", "change": offered("src/new.py")}).status_code == 303
            pid = str(proposal()["id"])
            assert post(root + "/changes", {"action": "approve", "id": pid}, "bob").status_code == 303
            assert git_sender.send_one() is True and git("--git-dir", str(bare), "show", f"tracepilot/{pid}:src/new.py") == "print(3)"
            assert proposal()["state"] == "sent"
            # On GitHub, anyone can open the pull request from a link when no GitHub App does it.
            with db() as c:
                c.execute("UPDATE git_connection SET host='github.com'")
            assert f"https://github.com/team/sales/pull/new/tracepilot/{pid}" in get(root + "/changes").text
            with db() as c:
                c.execute("UPDATE git_connection SET host=%s", (f"[127.0.0.1]:{server.port}",))

            runtime(client, post, get, root, sid, git, bare, temp, proposal)

            # A replaced key is useless at once. The repository stays readable until the new one is registered.
            sealed = row()["sealed_key"]
            assert act("replace_key", "bob").status_code == 403
            stale = str(row()["id"])
            assert act("replace_key").status_code == 303
            assert post(page, {"action": "disconnect", "id": stale}).status_code == 409
            fresh = sync()
            assert fresh["public_key"] not in (None, key) and fresh["sealed_key"] != sealed and not fresh["writable"]
            assert get(root + "/git").status_code == 200
            assert post(root + "/changes", {"action": "propose", "revision": base, "change": "x"}).status_code == 409
            server.register((fresh["public_key"], "write"))
            act("check")
            assert sync()["writable"]
            # A proposal whose key went away meanwhile is not sent.
            assert post(root + "/files", {"file": (BytesIO(b"x\n"), "repo/x.txt")}).status_code == 302
            assert post(root + "/changes", {"action": "propose", "revision": row()["revision"], "change": offered("x.txt")}).status_code == 303
            pid = str(proposal()["id"])
            # Another repository gets another key, and proposals for the previous one end.
            assert act("connect", repository="team/other").status_code == 303
            assert proposal()["state"] == "failed" and row()["public_key"] is None and row()["bundle"] is None and get(root + "/git").status_code == 303
            assert not [item for item in blobs.inventory(sid) if str(item[0]) == str(fresh["bundle"])]
            # A result for the previous connection is dropped with its files.
            late = sync()
            act("connect", repository=address)
            late = sync()
            server.register((late["public_key"], "read"))
            act("check")

            def replaced(item):
                found = read(item)
                with db() as c:
                    c.execute("DELETE FROM git_connection")
                return found
            read, count = git_sync.read, len(list(blobs.inventory(sid)))
            with patch.object(git_sync, "read", replaced):
                assert git_sync.sync_one() is True
            assert len(list(blobs.inventory(sid))) == count
            # As deployed, up to disconnecting.
            assert act("connect", repository=address).status_code == 303
            once = [sys.executable, "-m", "service.git_sender", "--once"]
            assert run(once, capture_output=True).returncode == 0
            server.register((row()["public_key"], "read"))
            act("check")
            done = run(once, capture_output=True, text=True)
            assert done.returncode == 0 and row()["bundle"], done.stderr
            assert "PRIVATE" not in done.stderr
            assert act("disconnect").status_code == 303 and row() is None and get(root + "/git", "carol").status_code == 303
            with db() as c:
                actions = [entry["action"] for entry in c.execute("SELECT action FROM workspace_audit WHERE action LIKE 'git_%%' AND actor='alice' ORDER BY id")]
            assert {"git_connected", "git_key_replaced", "git_disconnected"} <= set(actions)
            assert "PRIVATE" not in server.log.read_text()
            short = run(once, env=dict(os.environ, TRACEPILOT_GIT_KEY_SECRET="short"), capture_output=True, text=True)
            assert short.returncode == 2 and "32 bytes" in short.stderr
        finally:
            server.stop()
    print("Workspace keys, repository copies, write access, proposals and Git in runs passed.")


def runtime(client, post, get, root, sid, git, bare, temp, proposal):
    """What the worker sets up, with the real git command against the real service."""
    server = make_server("127.0.0.1", 0, app, threaded=True)
    Thread(target=server.serve_forever, daemon=True).start()
    host = f"http://127.0.0.1:{server.server_port}"
    with db() as c:
        chat = c.execute("INSERT INTO analysis_session(owner_id,storage_id) VALUES ('alice',%s) RETURNING id", (sid,)).fetchone()["id"]
        rid = str(c.execute("SELECT submit_analysis('alice',%s,gen_random_uuid(),'Change it') AS id", (chat,)).fetchone()["id"])
        c.execute("UPDATE analysis_run SET status='running',started_at=now() WHERE id=%s", (rid,))
        c.execute("DELETE FROM workspace_file WHERE path='repo/src/old.py'")
    url = f"{host}/internal/{rid}"
    task = client.get(f"/internal/{rid}/input", headers={"Authorization": "Bearer " + token(rid)}).json
    connection = task["git"]
    assert connection["branch"] == "trunk" and connection["deleted"] == ["src/old.py"] and connection["push"]
    assert not {"public_key", "sealed_key"} & connection.keys() and "ssh-ed25519" not in json.dumps(task)
    endpoint = f"/internal/{rid}/git/repo.git/info/refs?service=git-upload-pack"
    assert client.get(endpoint).status_code == 401 and client.get(endpoint, auth=("run", "wrong")).status_code == 401
    assert client.get(endpoint, headers={"Authorization": "Basic é"}).status_code == 401
    assert client.get(endpoint.replace("upload", "other"), auth=("run", token(rid))).status_code == 403

    def start(name, files):
        home, space = temp / f"home-{name}", temp / f"space-{name}"
        home.mkdir()
        for path, content in files.items():
            (space / path).parent.mkdir(parents=True, exist_ok=True)
            (space / path).write_text(content)
        env = {"PATH": os.environ["PATH"], "HOME": str(home), "RUN_TOKEN": token(rid), "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}
        assert git_runtime.install(home, space, env, connection, url, ["repo/README.md"])

        def command(*args, code=0, cwd=space / "repo"):
            done = run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True)
            assert done.returncode == code, (args, done.stdout, done.stderr)
            return done.stdout.strip() if code == 0 and args[0] != "push" else done.stderr
        return home, space, env, command
    original = {"repo/src/total.py": hashlib.sha256(b"print('mine')\n").digest()}
    home, space, env, command = start("one", {"repo/src/total.py": "print('mine')\n", "data.csv": "a\n"})
    # No Git command, no checkout.
    assert not git_runtime.untouched(home, space) and sorted(path.name for path in (space / "repo").iterdir()) == ["src"]
    status = command("status", "--short")
    # Deferred README.md looks unchanged, src/old.py stays deleted, and the file of the workspace wins.
    assert status == "M src/total.py\n D src/old.py".strip() or set(line.strip() for line in status.splitlines()) == {"M src/total.py", "D src/old.py"}, status
    assert (space / "repo/docs/분석 자료.md").read_text() == "text\n" and not (space / "repo/README.md").exists()
    assert command("log", "--format=%s") == "second\nbase" and command("rev-parse", "--abbrev-ref", "HEAD@{upstream}") == "origin/trunk"
    assert set(git_runtime.untouched(home, space)) == {"repo/docs/분석 자료.md"}
    # The credential is only in the environment. Every usual address leads to the service, others lead nowhere.
    assert token(rid) not in "".join(path.read_text(errors="ignore") for path in home.rglob("*") if path.is_file())
    clones = temp / "clones"
    clones.mkdir()
    for index, address in enumerate(connection["urls"]):
        command("clone", "-q", address, str(clones / str(index)), cwd=temp)
        assert (clones / str(index) / "README.md").read_text() == "# Sales\n"
    assert command("ls-remote", "origin").splitlines()[1:] == [command("rev-parse", "origin/trunk") + "\trefs/heads/trunk"]
    # Objects of other branches are not handed out even by name.
    other = git("commit-tree", "HEAD^{tree}", "-m", "hidden")
    refused = run(["git", "fetch", "origin", other], cwd=space / "repo", env=env, capture_output=True, text=True)
    assert refused.returncode and ("not our ref" in refused.stderr or "unadvertised object" in refused.stderr), refused

    # A push becomes a proposal and reaches the repository only after somebody else approves it.
    refs = git("--git-dir", str(bare), "for-each-ref")
    command("switch", "-qc", "topic")
    (space / "repo/src/total.py").write_text("print('agent')\n")
    (space / "repo/tool.py").write_text("print('new')\n")
    command("add", "-A")
    command("commit", "-qm", "Improve totals\n\nBecause of $(id) `id` 'quotes'")
    said = command("push", "origin", "HEAD")
    first = proposal()
    assert f"changes?review={first['id']}" in said and "Change proposal created: Improve totals" in said, said
    assert (first["state"], first["author"], first["pushed"], first["session_id"]) == ("pending", "alice", True, chat)
    assert first["description"] == "Because of $(id) `id` 'quotes'" and git("--git-dir", str(bare), "for-each-ref") == refs
    with db() as c:
        files = {item["path"]: item["action"] for item in c.execute("SELECT path,action FROM git_proposal_file WHERE proposal_id=%s", (first["id"],))}
    assert files == {"repo/src/total.py": "updated", "repo/tool.py": "created", "repo/src/old.py": "deleted"}
    # The next push of the chat replaces the open one. The reviewer cannot approve the old one by accident.
    (space / "repo/tool.py").write_text("print('better')\n")
    command("commit", "-qam", "Better")
    command("push", "origin", "HEAD")
    second = proposal()
    assert second["id"] != first["id"]
    changes = root + "/changes"
    assert "newer push" in get(changes).text and "Pushed from a chat" in get(changes).text
    assert post(changes, {"action": "approve", "id": str(first["id"])}, "bob").status_code == 404
    assert post(changes, {"action": "approve", "id": str(second["id"])}).status_code == 403
    assert "better" in get(f"{changes}?review={second['id']}", "bob").text
    assert post(changes, {"action": "approve", "id": str(second["id"])}, "bob").status_code == 303
    assert "already contains" in command("push", "origin", "HEAD", code=1)
    assert git_sender.send_one() is True
    branch = f"tracepilot/{second['id']}"
    assert git("--git-dir", str(bare), "show", branch + ":tool.py") == "print('better')"
    assert "src/old.py" not in git("--git-dir", str(bare), "ls-tree", "-r", "--name-only", branch)

    # Pushes that cannot become a proposal are refused with the reason, and leave no files behind.
    from service import blobs
    stored = {str(item[0]) for item in blobs.inventory(sid)}
    command("switch", "-qc", "bad", "origin/trunk")
    cases = ((".github/workflows/run.yml", "on: push", "cannot be proposed"), ("big.txt", "x" * 70000, "64 KiB"), ("nul.bin", "a\0b", "64 KiB"))
    for name, content, reason in cases:
        path = space / "repo" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        command("add", name)
        command("commit", "-qm", name)
        assert reason in command("push", "origin", "HEAD", code=1), name
        command("reset", "-q", "--hard", "HEAD~1")
    os.symlink("/etc/passwd", space / "repo/link")
    command("add", "link")
    command("commit", "-qm", "link")
    assert "regular files" in command("push", "origin", "HEAD", code=1)
    command("reset", "-q", "--hard", "HEAD~1")
    (space / "repo/run.sh").write_text("echo\n")
    command("add", "run.sh")
    command("update-index", "--chmod=+x", "run.sh")
    command("commit", "-qm", "executable")
    assert "regular files" in command("push", "origin", "HEAD", code=1)
    command("reset", "-q", "--hard", "HEAD~1")
    # A small push that unpacks into a large file is refused without filling the memory of the service.
    with open(space / "repo/huge", "wb") as huge:
        huge.truncate(1_500_000_000)
    command("add", "huge")
    command("commit", "-qm", "huge")
    assert "64 KiB" in command("push", "origin", "HEAD", code=1)
    command("reset", "-q", "--hard", "HEAD~1")
    for index in range(21):
        (space / f"repo/many{index}").write_text("x")
    command("add", ".")
    command("commit", "-qm", "many")
    assert "changes 21" in command("push", "origin", "HEAD", code=1)
    command("reset", "-q", "--hard", "HEAD~1")
    command("tag", "v1")
    assert "Tags" in command("push", "origin", "v1", code=1)
    assert "no new commits" in command("push", "origin", "HEAD", code=1)
    command("push", "origin", ":trunk", code=1)
    command("commit", "-q", "--allow-empty", "-m", "empty")
    assert "1 to 20 files" in command("push", "origin", "HEAD", code=1)
    assert {str(item[0]) for item in blobs.inventory(sid)} == stored and proposal()["id"] == second["id"]
    # Review mode needs approval for anything outside, and an ended run loses access.
    with db() as c:
        c.execute("UPDATE analysis_run SET execution_mode='review' WHERE id=%s", (rid,))
    (space / "repo/late.txt").write_text("late")
    command("add", "late.txt")
    command("commit", "-qm", "late")
    assert "403" in command("push", "origin", "HEAD", code=1)
    with db() as c:
        c.execute("UPDATE analysis_run SET execution_mode='agent' WHERE id=%s", (rid,))
        c.execute("UPDATE git_connection SET writable=false")
    assert "only read" in command("push", "origin", "HEAD", code=1)
    with db() as c:
        c.execute("UPDATE git_connection SET writable=true")

    # Afterwards only the work of the run is left in the workspace.
    command("switch", "-q", "topic")
    (space / "nested").mkdir()
    command("init", "-q", str(space / "nested"))
    (space / "nested/keep.txt").write_text("keep")
    (space / "repo/link2").symlink_to("/etc/passwd")
    git_runtime.tidy(home, space, original, ["repo/empty"])
    left = {path.relative_to(space).as_posix() for path in space.rglob("*") if path.is_file() and not path.is_symlink()}
    assert left == {"data.csv", "repo/src/total.py", "repo/tool.py", "nested/keep.txt"}, left
    assert not list(space.rglob(".git")) and not (space / "repo/docs").exists()
    # A file of the workspace in the way is reported, and Git still works elsewhere.
    home, space, env, command = start("two", {"repo": "a file"})
    assert "could not be checked out" in run(["git", "status"], cwd=space, env=env, capture_output=True, text=True).stderr
    command("clone", "-q", connection["urls"][0], "copy", cwd=space)
    git_runtime.tidy(home, space, {})
    assert (space / "repo").read_text() == "a file"
    with db() as c:
        c.execute("UPDATE analysis_run SET status='succeeded',answer='x',finished_at=now() WHERE id=%s", (rid,))
    assert run(["git", "ls-remote", connection["urls"][0]], env=env, capture_output=True).returncode != 0
    assert client.get(endpoint, auth=("run", token(rid))).status_code == 404


if __name__ == "__main__":
    main()

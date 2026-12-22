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
from zipfile import ZipFile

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
    accepted = {
        "git@github.com:team/sales.git": ("github.com", "team/sales", "git@github.com:team/sales.git"),
        " https://GitHub.com/team/sales/tree/main ": ("github.com", "team/sales", "git@github.com:team/sales.git"),
        "ssh://git@ssh.github.com:443/team/a.b.git": ("[ssh.github.com]:443", "team/a.b", "ssh://git@ssh.github.com:443/team/a.b.git"),
        "https://gitlab.com/group/sub/app/-/tree/main": ("gitlab.com", "group/sub/app", "git@gitlab.com:group/sub/app.git"),
        "ssh://git@bitbucket.corp.example:7999/proj/repo.git": ("[bitbucket.corp.example]:7999", "proj/repo", "ssh://git@bitbucket.corp.example:7999/proj/repo.git"),
        "git@ssh.dev.azure.com:v3/org/project/repo": ("ssh.dev.azure.com", "v3/org/project/repo", "git@ssh.dev.azure.com:v3/org/project/repo"),
        "deploy@10.0.0.5:/srv/git/app.git": ("10.0.0.5", "srv/git/app", "deploy@10.0.0.5:/srv/git/app.git"),
        "gitea.example:app": ("gitea.example", "app", "git@gitea.example:app"),
        "ssh://host.example/~me/app.git": ("host.example", "~me/app", "ssh://git@host.example/~me/app.git")}
    for value, expected in accepted.items():
        assert git_connections.parse(value) == expected, (value, git_connections.parse(value))
    for value in ("", "team", "team/sales", "https://user:secret@github.com/team/sales", "file:///etc/passwd", "git@github.com:../x", "git@github.com:team/..",
                  "http://github.com/team/x", "git@github.com:-x/y", "ssh://git@github.com:x/a/b", "git@host:team/sales;id", "git@host:team/sa les", "ssh://git@host:0/a",
                  "https://github.com/team/sales?x=1", "ssh://-oProxyCommand=x/a/b", "-oProxyCommand=x@host:a/b", "git@-oProxyCommand=x:a/b", "ext::sh -c id", "git@host:a//b"):
        try:
            raise AssertionError((value, git_connections.parse(value)))
        except ValueError:
            pass
    pages = {host: git_connections.pages({"host": host, "repository": "a/b"}) for host in ("[ssh.github.com]:443", "gitlab.com", "bitbucket.org", "git.example.com")}
    assert pages["[ssh.github.com]:443"]["register"] == "https://github.com/a/b/settings/keys/new" and pages["gitlab.com"]["pull"].startswith("https://gitlab.com/a/b/-/merge_requests/new")
    assert pages["bitbucket.org"] and not pages["git.example.com"]
    # Rows of the previous version have no address.
    assert git_connections.remote({"host": "[h.example]:22022", "repository": "a/b", "address": None}) == "ssh://git@h.example:22022/a/b.git"
    # Only published addresses, unless the operator lists a server of a private network. Loopback and link-local never.
    def allowed(ip, listed="", host="git.example.com"):
        with patch("socket.getaddrinfo", lambda *args, **options: [(2, 1, 6, "", (value, 22)) for value in ip.split()]), patch.dict(os.environ, TRACEPILOT_GIT_HOSTS=listed):
            try:
                return git_sync.server_address(host)
            except git_sync.Problem as error:
                return str(error)
    assert allowed("8.8.8.8") == ("8.8.8.8", 22) and allowed("10.1.2.3") == allowed("8.8.8.8 10.1.2.3") == "private"
    assert allowed("10.1.2.3", "other, git.example.com") == ("10.1.2.3", 22) and allowed("10.1.2.3", "git.example.com:7999") == "private"
    assert allowed("10.1.2.3", "git.example.com:7999", "[git.example.com]:7999") == ("10.1.2.3", 7999)
    assert allowed("127.0.0.1", "git.example.com") == allowed("169.254.169.254", "git.example.com") == "private"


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
            assert act("connect", repository="file:///etc").status_code == 400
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
            assert first["public_key"] in shown and "Confirm the server" not in shown
            # Only servers with a known page get a link to register the key.
            assert "noopener" not in shown.split("<h2>Public key</h2>")[1].split("</section>")[0]
            with db() as c:
                c.execute("UPDATE git_connection SET host='gitlab.com'")
            assert 'href="https://gitlab.com/team/sales/-/settings/repository' in get(page).text
            with db() as c:
                c.execute("UPDATE git_connection SET host=%s", (f"[127.0.0.1]:{server.port}",))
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
                assert sync()["problem"] == "host_key" and "another key than before" in get(page).text

            # A read-only key gives the files of the default branch to every editor.
            act("check")
            ready = sync()
            assert (ready["problem"], ready["current_branch"], ready["writable"], ready["requested"]) == (None, "trunk", False, False), ready
            assert ready["revision"] == git("rev-parse", "HEAD") and not ready["due"]
            assert get(root + "/git", "carol").location.endswith(root + "?folder=repo") and get(root + "/git", "dave").status_code == 404
            assert post(root + "/git", {"revision": ready["revision"], "path": "repo/src/old.py"}).status_code == 404
            mount(client, post, get, root)
            assert "Read only" in get(page, "carol").text and 'value="connect"' not in get(page, "carol").text
            assert "can only read the repository" in get(root + "/changes").text
            # One copy that nobody changed, one deletion and one change, as runs and uploads leave them.
            for name, content in (("total.py", b"print(1)\n"), ("old.py", b"old\n")):
                assert post(root + "/files", {"folder": "repo/src", "file": (BytesIO(content), name)}).status_code == 302
            assert post(root + "/files", {"folder": "repo", "file": (BytesIO(b"mine\n"), "README.md")}).status_code == 302
            assert post(root + "/manage", {"folder": "repo/src", "action": "delete", "source": "old.py"}).status_code == 302
            assert "old.py" not in get(root + "?folder=repo/src").text and get(root + "/download?path=repo/src/old.py").status_code == 404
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
            # The unchanged copy follows the repository again. The change and the deletion stay.
            assert get(root + "/download?path=repo/src/total.py").data == b"print(2)\n"
            assert get(root + "/download?path=repo/README.md").data == b"mine\n" and get(root + "/download?path=repo/src/old.py").status_code == 404
            offers = re.findall(r'name="change" value="([^"]+)"', get(root + "/changes").text)
            assert sorted(value.split(":", 1)[1] for value in offers) == ["repo/README.md", "repo/src/old.py"]
            compared = get(root + "/git?path=repo/README.md").text
            assert "+mine" in compared and "Import" not in compared
            assert post(root + "/changes", {"action": "reset", "change": "deleted:repo/README.md"}).status_code == 409
            assert post(root + "/changes", {"action": "reset", "change": [value for value in offers if "README" in value]}, "dave").status_code == 404
            assert post(root + "/changes", {"action": "reset", "change": offers}, "carol").status_code == 303
            assert get(root + "/download?path=repo/README.md").data == b"# Sales\n" and get(root + "/download?path=repo/src/old.py").data == b"old\n"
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
            assert row()["public_key"] == key and sync()["problem"] == "branch" and get(root + "?folder=repo").status_code == 200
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
            # Anyone can open the pull or merge request from a link, or from the name of the branch on other servers.
            assert f"<code>tracepilot/{pid}</code>" in get(root + "/changes").text
            for host, link in (("github.com", "/pull/new/"), ("gitlab.com", "/-/merge_requests/new?merge_request%5Bsource_branch%5D=")):
                with db() as c:
                    c.execute("UPDATE git_connection SET host=%s", (host,))
                assert f"https://{host}/team/sales{link}tracepilot/{pid}" in get(root + "/changes").text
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
            assert "README.md" in get(root + "?folder=repo").text
            assert post(root + "/changes", {"action": "propose", "revision": base, "change": "x"}).status_code == 409
            server.register((fresh["public_key"], "write"))
            act("check")
            assert sync()["writable"]
            # A proposal whose key went away meanwhile is not sent.
            assert post(root + "/files", {"file": (BytesIO(b"x\n"), "repo/x.txt")}).status_code == 302
            assert post(root + "/changes", {"action": "propose", "revision": row()["revision"], "change": offered("x.txt")}).status_code == 303
            pid = str(proposal()["id"])
            # Another repository gets another key, and proposals for the previous one end.
            assert act("connect", repository="git@git.example.com:team/other").status_code == 303
            assert proposal()["state"] == "failed" and row()["public_key"] is None and row()["bundle"] is None and get(root + "/git").status_code == 303
            assert not [item for item in blobs.inventory(sid) if str(item[0]) == str(fresh["bundle"])]
            # A result for the previous connection is dropped with its files.
            with patch("socket.getaddrinfo", lambda *args, **options: [(2, 1, 6, "", ("10.0.0.7", 22))]):
                late = sync()
            assert late["public_key"] and late["problem"] == "private" and "System settings → Git servers" in get(page).text
            internal(post, get, sync, row)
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
            stranger(server, act, sync, row, post, get, page, address)
            # As deployed, up to disconnecting.
            assert act("disconnect").status_code == 303 and act("connect", repository=address).status_code == 303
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


def mount(client, post, get, root):
    """The repository is a folder of the workspace for everyone who can edit it."""
    assert "?folder=repo" in get(root, "carol").text and "folder=repo" not in get(root, "dave").text
    listing = get(root + "?folder=repo", "carol").text
    assert "README.md" in listing and 'data-name="src" data-mounted' in listing and "trunk" in listing and "total.py" not in listing
    assert "total.py" in get(root + "?folder=repo/src").text and get(root + "?folder=repo/none").status_code == 200
    # Viewers see the files of the workspace only.
    assert "README.md" not in get(root + "?folder=repo", "dave").text
    file = root + "/download?path=repo/docs/분석 자료.md"
    assert get(file, "carol").data == b"text\n" and get(file, "dave").status_code == 404 and get(file, "operator").status_code == 404
    for path in ("repo/none", "repo/src", "repo/../x", "repo"):
        assert get(root + "/download?path=" + path).status_code in (400, 404), path
    assert get(root + "/image?path=repo/README.md").status_code == 415
    assert get(root + "/search?q=TOTAL").json == ["repo/src/total.py"] and get(root + "/search?q=total", "dave").json == []
    assert get(root + "/search?folders=1&q=repo/s").json == ["repo/src/", "repo/src/old.py", "repo/src/total.py"]
    assert "repo/src/total.py" in get(root + "?find=total").text
    with ZipFile(BytesIO(post(root + "/archive", {"folder": "", "name": "repo"}).data)) as archive:
        assert set(archive.namelist()) == {"repo/README.md", "repo/src/total.py", "repo/src/old.py", "repo/docs/분석 자료.md"}
        assert archive.read("repo/src/total.py") == b"print(1)\n"
    assert post(root + "/archive", {"folder": "", "name": "repo"}, "dave").status_code == 404
    sid = root.split("/")[-1]
    assert post("/sessions", {"storage": sid, "reference": "repo/README.md"}).status_code == 302
    assert post("/sessions", {"storage": sid, "reference": "repo/none"}).status_code == 404
    # The files of the repository change through proposals only.
    assert post(root + "/manage", {"folder": "repo", "action": "delete", "source": "README.md"}).status_code == 404


def internal(post, get, sync, row):
    """Administrators allow servers of internal networks. The connection above waits for git.example.com."""
    def servers(action, server, user="operator"):
        return post("/admin/git-servers", {"action": action, "server": server}, user)

    def saved():
        with db() as c:
            return [item["server"] for item in c.execute("SELECT server FROM git_internal_server ORDER BY server")]
    for user in ("alice", "dave"):
        assert servers("add", "git.example.com", user).status_code == 403 and get("/admin/system", user).status_code == 403
    for value in ("", "git@host", "host/path", "host:0", "host:70000", "127.0.0.1", "169.254.169.254", "8.8.8.8", "localhost", "127.1", "a b", "https://host"):
        assert "git_servers=invalid" in servers("add", value).location, value
    assert saved() == [] and servers("other", "host").status_code == 400
    with patch.dict(os.environ, TRACEPILOT_GIT_HOSTS="fixed.example:7999"):
        text = get("/admin/system", "operator").text
    assert "fixed.example:7999" in text and "Waiting for permission" in text and 'value="git.example.com:22"' in text
    with patch.dict(os.environ, TRACEPILOT_GIT_CONNECTIONS="false"):
        assert "Internal Git servers" not in get("/admin/system", "operator").text and servers("add", "x.example").status_code == 404
    # A different port does not help. The right entry lets the connection continue by itself.
    assert servers("add", " GIT.example.com:7999 ").status_code == 303 and saved() == ["git.example.com:7999"] and not row()["due"]
    assert servers("add", "git.example.com:22").location.endswith("git_servers=saved#git-servers") and row()["due"]
    assert servers("add", "git.example.com:22").status_code == 303
    key = "ssh-ed25519 " + git_connections.GITHUB_KEYS.split()[1]
    names = patch("socket.getaddrinfo", lambda *args, **options: [(2, 1, 6, "", ("10.0.0.7", 22))])
    with names, patch.object(git_sync, "scan", lambda item: git_sync.server_address(item["host"]) and key):
        assert sync()["host_keys"] == key and row()["problem"] is None
    text = get("/admin/system", "operator").text
    assert "Waiting for permission" not in text and "operator ·" in text
    # Removing a server also stops the credentials of confirmed connections. Entries without a port cover all of them.
    item = {**row(), "host_confirmed": True}
    with names:
        with git_sync.credentials(item):
            pass
        assert servers("remove", "git.example.com:22").status_code == 303 and servers("remove", "git.example.com:7999").status_code == 303 and saved() == []
        try:
            with git_sync.credentials(item):
                raise AssertionError("The server was removed")
        except git_sync.Problem as error:
            assert str(error) == "private"
        servers("add", "git.example.com")
        with git_sync.credentials(item):
            pass
    servers("remove", "git.example.com")


def stranger(server, act, sync, row, post, get, page, address):
    """A server that nobody verified. The owner confirms its fingerprint before the key of the workspace is used."""
    known = os.environ.pop("TRACEPILOT_GIT_KNOWN_HOSTS")
    try:
        act("disconnect")
        assert act("connect", repository=address).status_code == 303
        with patch("service.connections.public_address", return_value=True):
            met = sync()
        assert met["public_key"] and met["problem"] is None and git_sync.sync_one() is None
        shown = check_output(["ssh-keygen", "-lf", str(server.folder / "host.pub")], text=True).split()[1]
        text = get(page).text
        assert shown.startswith("SHA256:") and shown in text and "Confirm the server" in text and shown not in get(page, "bob").text
        server.register((met["public_key"], "read"))
        attempts = server.log.read_text()
        # Nothing is sent before, whatever the page is asked for.
        act("check")
        with patch("service.connections.public_address", return_value=True):
            sync()
        assert server.log.read_text() == attempts and not row()["bundle"]
        assert act("trust", fingerprint="SHA256:other").status_code == 409 and act("trust", "bob", fingerprint=shown).status_code == 403
        assert act("trust", fingerprint=shown).status_code == 303 and "The fingerprint matches" not in get(page).text
        # The address is checked again for every connection. A withdrawn server stops, and its last files stay.
        act("check")
        assert sync()["problem"] == "private" and not row()["bundle"]
        act("check")
        reachable = patch("service.connections.public_address", return_value=True)
        with reachable:
            assert sync()["bundle"]
        act("check")
        assert sync()["problem"] == "private" and row()["bundle"] and "stay available" in get(page).text
        reachable.start()
        # Another key later stops the connection until the owner looks again.
        with db() as c:
            c.execute("UPDATE git_connection SET host_keys=%s", (git_connections.GITHUB_KEYS.splitlines()[0].strip(),))
        act("check")
        assert sync()["problem"] == "host_key" and "Check the server again" in get(page).text
        assert act("scan").status_code == 303 and not row()["host_confirmed"]
        assert shown in [value for _, value in git_connections.fingerprints(sync()["host_keys"])]
        # Another repository on a confirmed server does not ask again.
        assert act("trust", fingerprint=shown).status_code == 303 and act("connect", repository=address.replace("sales", "other")).status_code == 303
        assert row()["host_confirmed"] and row()["public_key"] is None
        fingerprint(server, act, sync, row, post, get, page, address, shown)
    finally:
        patch.stopall()
        os.environ["TRACEPILOT_GIT_KNOWN_HOSTS"] = known


def fingerprint(server, act, sync, row, post, get, page, address, shown):
    """An administrator confirms the server for all workspaces, so owners are not asked."""
    host, entry = f"127.0.0.1:{server.port}", f"[127.0.0.1]:{server.port}"
    other = git_connections.GITHUB_KEYS.splitlines()[0].strip()

    def keys(action, value=host, user="operator", **data):
        return post("/admin/git-servers/keys", {"action": action, "server": value, **data}, user)

    def saved():
        with db() as c:
            return c.execute("SELECT * FROM git_known_server WHERE host=%s", (entry,)).fetchone()

    def offered():
        found = re.search(r'name="fingerprints" value="([^"]+)"', get("/admin/system", "operator").text)
        return found and found[1]
    act("disconnect")
    assert act("connect", repository=address).status_code == 303
    first = sync()
    assert not first["host_confirmed"] and "Confirm the server" in get(page).text
    text = get("/admin/system", "operator").text
    assert "Used without a confirmed fingerprint" in text and f"Check fingerprint {host}" in text
    assert keys("check", user="alice").status_code == 403 and keys("confirm", user="dave").status_code == 403
    for value, result in (("git@host", "invalid"), ("github.com", "known"), ("ssh.github.com:443", "known")):
        assert f"git_keys={result}" in keys("check", value).location
    assert keys("other").status_code == 400 and "git_keys=changed" in keys("confirm").location and git_sync.inspect_one() is None
    assert "git_keys=checking" in keys("check").location and "Asking the server" in get("/admin/system", "operator").text
    # Nothing is trusted before the confirmation, which has to name the fingerprints shown.
    assert git_sync.inspect_one() is True and git_sync.inspect_one() is None and shown in offered().split()
    assert "git_keys=changed" in keys("confirm", fingerprints="SHA256:other").location and "Confirm the server" in get(page).text
    assert "git_keys=confirmed" in keys("confirm", fingerprints=offered()).location
    assert (saved()["confirmed_by"], saved()["found_keys"]) == ("operator", None) and shown in get("/admin/system", "operator").text
    text = get(page).text
    assert "Confirm the server" not in text and "Used without" not in get("/admin/system", "operator").text
    server.register((first["public_key"], "read"))
    act("check")
    assert sync()["bundle"] and not row()["host_confirmed"]
    # Checking again without a change needs no decision.
    keys("check")
    assert git_sync.inspect_one() and offered() is None and saved()["host_keys"]
    # The keys of the administrator count, also against others that the owner confirmed.
    with db() as c:
        c.execute("UPDATE git_connection SET host_keys=%s,host_confirmed=true", (other,))
    act("check")
    assert sync()["problem"] is None
    # A changed key stops the connection. The old one stays in force until an administrator confirms the new one.
    with db() as c:
        c.execute("UPDATE git_known_server SET host_keys=%s", (other,))
        c.execute("UPDATE git_connection SET host_keys=NULL,host_confirmed=false")
    act("check")
    assert sync()["problem"] == "host_key"
    text = get(page).text
    assert "that an administrator confirmed" in text and "Check the server again" not in text
    assert "presented another key to a workspace" in get("/admin/system", "operator").text
    keys("check")
    assert git_sync.inspect_one() and saved()["host_keys"] == other and "now presents other fingerprints" in get("/admin/system", "operator").text
    assert not row()["due"] and "git_keys=confirmed" in keys("confirm", fingerprints=offered()).location and row()["due"]
    assert sync()["problem"] is None
    # After the removal the owner is asked, and the last files stay.
    assert "git_keys=removed" in keys("remove").location and saved() is None and row()["due"]
    assert sync()["bundle"] and "Confirm the server" in get(page).text and shown in get(page).text
    # An internal server also has to be allowed, and one that does not answer is reported.
    patch.stopall()
    keys("check")
    assert git_sync.inspect_one() is False and saved()["problem"] == "private" and "allowed servers above" in get("/admin/system", "operator").text
    keys("check")
    with patch.object(git_sync, "server_address", side_effect=git_sync.Problem("host")):
        assert git_sync.inspect_one() is False and saved()["problem"] == "host"
    keys("remove")
    with patch.dict(os.environ, TRACEPILOT_GIT_KNOWN_HOSTS=f"# note\nfixed.example {other}\nbroken x y"):
        text = get("/admin/system", "operator").text
    assert "fixed.example:22" in text and "TRACEPILOT_GIT_KNOWN_HOSTS" in text and "SHA256:+DiY3wvvV6TuJJhbpZisF/zLDA0zPMSvHdkr4UvCOqU" in text


def runtime(client, post, get, root, sid, git, bare, temp, proposal):
    """What the worker sets up, with the real git command against the real service."""
    server = make_server("127.0.0.1", 0, app, threaded=True)
    Thread(target=server.serve_forever, daemon=True).start()
    host = f"http://127.0.0.1:{server.server_port}"
    with db() as c:
        chat = c.execute("INSERT INTO analysis_session(owner_id,storage_id) VALUES ('alice',%s) RETURNING id", (sid,)).fetchone()["id"]
        rid = str(c.execute("SELECT submit_analysis('alice',%s,gen_random_uuid(),'Change it') AS id", (chat,)).fetchone()["id"])
        c.execute("UPDATE analysis_run SET status='running',started_at=now() WHERE id=%s", (rid,))
        # A copy of this file was deleted in the workspace.
        c.execute("INSERT INTO workspace_blob_name VALUES (%s,gen_random_uuid(),'repo/src/old.py')", (sid,))
    url = f"{host}/internal/{rid}"
    task = client.get(f"/internal/{rid}/input", headers={"Authorization": "Bearer " + token(rid)}).json
    connection = task["git"]
    assert connection["branch"] == "trunk" and connection["bytes"] > 0 and connection["deleted"] == ["src/old.py"] and connection["push"]
    assert not {"public_key", "sealed_key"} & connection.keys() and "ssh-ed25519" not in json.dumps(task)
    endpoint = f"/internal/{rid}/git/repo.git/info/refs?service=git-upload-pack"
    assert client.get(endpoint).status_code == 401 and client.get(endpoint, auth=("run", "wrong")).status_code == 401
    assert client.get(endpoint, headers={"Authorization": "Basic é"}).status_code == 401
    assert client.get(endpoint.replace("upload", "other"), auth=("run", token(rid))).status_code == 403

    def start(name, files, mounted=True):
        home, space = temp / f"home-{name}", temp / f"space-{name}"
        home.mkdir()
        for path, content in files.items():
            (space / path).parent.mkdir(parents=True, exist_ok=True)
            (space / path).write_text(content)
        env = {"PATH": os.environ["PATH"], "HOME": str(home), "RUN_TOKEN": token(rid), "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}
        space.mkdir(exist_ok=True)
        assert git_runtime.mount(home, space, env, connection, url, ["repo/README.md"]) is mounted

        def command(*args, code=0, cwd=space / "repo"):
            done = run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True)
            assert done.returncode == code, (args, done.stdout, done.stderr)
            return done.stdout.strip() if code == 0 and args[0] != "push" else done.stderr
        return home, space, env, command
    original = {"repo/src/total.py": hashlib.sha256(b"print('mine')\n").digest()}
    home, space, env, command = start("one", {"repo/src/total.py": "print('mine')\n", "data.csv": "a\n"})
    # The files are there before the first command.
    assert (space / "repo/docs/분석 자료.md").read_text() == "text\n" and not (space / "repo/README.md").exists()
    status = command("status", "--short")
    # Deferred README.md looks unchanged, src/old.py stays deleted, and the file of the workspace wins.
    assert status == "M src/total.py\n D src/old.py".strip() or set(line.strip() for line in status.splitlines()) == {"M src/total.py", "D src/old.py"}, status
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
    home, space, env, command = start("two", {"repo": "a file"}, mounted=False)
    command("clone", "-q", connection["urls"][0], "copy", cwd=space)
    git_runtime.tidy(home, space, {})
    assert (space / "repo").read_text() == "a file"
    # A repository that does not fit is left out, and only the files of the workspace remain.
    with patch.object(git_runtime, "CHECKOUT_BYTES", 10):
        home, space, env, command = start("large", {"repo/src/total.py": "mine"}, mounted=False)
    assert [path.name for path in (space / "repo").rglob("*")] == ["src", "total.py"] and not (home / "repository").exists()
    with patch.object(git_runtime, "room", side_effect=OSError("full")):
        home, space, env, command = start("none", {}, mounted=False)
    assert not list(space.iterdir())
    with db() as c:
        c.execute("UPDATE analysis_run SET status='succeeded',answer='x',finished_at=now() WHERE id=%s", (rid,))
    assert run(["git", "ls-remote", connection["urls"][0]], env=env, capture_output=True).returncode != 0
    assert client.get(endpoint, auth=("run", token(rid))).status_code == 404


if __name__ == "__main__":
    main()

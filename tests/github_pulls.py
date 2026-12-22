"""Open and follow pull requests against a mock GitHub that checks credentials, permissions and paths."""
import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
import os
from pathlib import Path
import re
from subprocess import check_output, run
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import time
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat

from smoke import app, db
from service import git_sender, github_pulls

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
REPO = "team/sales"


class GitHub(BaseHTTPRequestHandler):
    pulls, runs, statuses, reviews, calls, answers = [], [], [], [], [], []
    lose_next_open = False
    remote = None

    def log_message(self, *_):
        pass

    def answer(self, code, body, **headers):
        data = json.dumps(body).encode()
        self.send_response(code)
        for name, value in {"Content-Length": str(len(data)), **headers}.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(data)

    def identity(self):
        head, body, signature = self.headers["Authorization"].removeprefix("Bearer ").split(".")
        def decode(part):
            return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))
        KEY.public_key().verify(decode(signature), f"{head}.{body}".encode(), padding.PKCS1v15(), SHA256())
        claims = json.loads(decode(body))
        assert json.loads(decode(head))["alg"] == "RS256" and claims["iss"] == "123" and claims["iat"] < time.time() < claims["exp"] <= time.time() + 600

    def handle_call(self):
        url = urlsplit(self.path)
        query = {key: value[0] for key, value in parse_qs(url.query).items()}
        size = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(size)) if size else None
        self.calls.append((self.command, url.path, body))
        if self.answers:
            code, headers = self.answers.pop(0)
            return self.answer(code, {"message": "secret detail"}, **headers)
        if url.path == f"/repos/{REPO}/installation":
            self.identity()
            return self.answer(200, {"id": 7})
        if url.path == "/app/installations/7/access_tokens":
            self.identity()
            assert body == {"repositories": ["sales"], "permissions": {"pull_requests": "write", "checks": "read", "statuses": "read"}}
            return self.answer(201, {"token": "installation-token"})
        assert self.headers["Authorization"] == "Bearer installation-token"
        base = f"/repos/{REPO}"
        if url.path == base + "/pulls" and self.command == "GET":
            assert query["state"] == "all"
            return self.answer(200, [pull for pull in self.pulls if "team:" + pull["head"]["ref"] == query["head"]])
        if url.path == base + "/pulls":
            commit = run(["git", "--git-dir", self.remote, "rev-parse", "--verify", "-q", body["head"]], capture_output=True, text=True).stdout.strip()
            if not commit or body["base"] != "main" or any(pull["head"]["ref"] == body["head"] for pull in self.pulls):
                return self.answer(422, {"message": "Validation Failed"})
            number = len(self.pulls) + 1
            self.pulls.append({"number": number, "state": "open", "draft": False, "merged": False, "mergeable": None, "body": body["body"],
                               "title": body["title"], "html_url": f"https://github.com/{REPO}/pull/{number}", "head": {"ref": body["head"], "sha": commit}})
            if GitHub.lose_next_open:
                GitHub.lose_next_open = False
                return self.connection.close()
            return self.answer(201, self.pulls[-1])
        if found := re.fullmatch(base + r"/pulls/(\d+)(/reviews)?", url.path):
            return self.answer(200, self.reviews if found[2] else self.pulls[int(found[1]) - 1])
        if re.fullmatch(base + r"/commits/[0-9a-f]{40}/check-runs", url.path):
            page = (int(query["page"]) - 1) * 100
            return self.answer(200, {"total_count": len(self.runs), "check_runs": self.runs[page:page + 100]})
        if re.fullmatch(base + r"/commits/[0-9a-f]{40}/status", url.path):
            return self.answer(200, {"state": self.statuses[-1] if self.statuses else "pending", "total_count": len(self.statuses)})
        self.answer(404, {"message": "Not Found"})

    do_GET = do_POST = handle_call


def main():
    client = app.test_client()

    def post(path, data, user="alice"):
        return client.post(path, headers={"Origin": "https://test"}, data=data, auth=(user, "pw"))

    def page(user="alice", query=""):
        return client.get(url + query, auth=(user, "pw")).text
    root = post("/storage", {"name": "Repo"}).location
    sid = root.split("/")[-1]
    url = root + "/changes"
    assert post(root + "/sharing", {"member": "bob", "role": "admin"}).status_code == 302
    server = ThreadingHTTPServer(("127.0.0.1", 0), GitHub)
    Thread(target=server.serve_forever, daemon=True).start()
    with TemporaryDirectory() as folder:
        def git(*args):
            return check_output(["git", "-C", folder, "-c", "user.name=Test", "-c", "user.email=test@example.org", *args]).decode().strip()
        git("init", "-q", "-b", "main")
        (Path(folder) / "a.txt").write_text("a\n")
        git("add", ".")
        git("commit", "-qm", "base")
        base = git("rev-parse", "HEAD")
        dest = GitHub.remote = folder + "/remote.git"
        git("clone", "--bare", "-q", folder, dest)
        key = Path(folder) / "app.pem"
        key.write_bytes(KEY.private_bytes(Encoding.PEM, PrivateFormat.TraditionalOpenSSL, NoEncryption()))
        os.environ.update(TRACEPILOT_GIT_MIRRORS=json.dumps({sid: folder + "/.git"}), TRACEPILOT_GIT_REVIEW="true",
                          TRACEPILOT_GIT_DESTINATIONS=json.dumps({sid: dest}), NO_PROXY="127.0.0.1", no_proxy="127.0.0.1")

        def propose(name, **fields):
            assert post(root + "/files", {"file": (BytesIO(b"new\n"), "repo/" + name)}).status_code == 302
            change = re.search(rf'name="change" value="([^"]+:repo/{re.escape(name)})"', page())[1]
            assert post(url, {"action": "propose", "revision": base, "change": change, "title": name, **fields}).status_code == 303
            with db() as c:
                return str(c.execute("SELECT id FROM git_proposal ORDER BY created_at DESC LIMIT 1").fetchone()["id"])

        def approve(pid):
            assert post(url, {"action": "approve", "id": pid}, "bob").status_code == 303

        def pull(pid):
            with db() as c:
                return c.execute("SELECT *,extract(epoch FROM next_at-now())::float AS wait FROM git_pull_request WHERE proposal_id=%s", (pid,)).fetchone()

        def due(pid):
            with db() as c:
                c.execute("UPDATE git_pull_request SET next_at=now() WHERE proposal_id=%s", (pid,))
        # Without a repository a branch is all there is, even if one is connected later.
        plain = propose("plain.txt")
        assert "pull request" not in page("bob", "?review=" + plain)
        approve(plain)
        assert git_sender.send_one() is True and pull(plain) is None and github_pulls.step() is None

        # Settings of the sender are checked at the start. The web keeps working without the credentials.
        for value in ("[]", '{"x": {}}', json.dumps({sid: {"repository": "team/../x"}}), json.dumps({sid: {"repository": REPO, "token": "x"}}),
                      json.dumps({sid: {"repository": REPO, "base": "a b"}})):
            os.environ["TRACEPILOT_GITHUB_REPOSITORIES"] = value
            try:
                github_pulls.check()
            except ValueError:
                assert github_pulls.repository(sid) is None
            else:
                raise AssertionError(value)
        os.environ["TRACEPILOT_GITHUB_REPOSITORIES"] = json.dumps({sid: {"repository": REPO}})
        stopped = run([sys.executable, "-m", "service.git_sender", "--once"], capture_output=True, text=True)
        assert stopped.returncode == 2 and "TRACEPILOT_GITHUB_APP_ID" in stopped.stderr
        os.environ.update(TRACEPILOT_GITHUB_API=f"http://127.0.0.1:{server.server_port}", TRACEPILOT_GITHUB_APP_ID="123",
                          TRACEPILOT_GITHUB_APP_KEY_FILE=str(key))
        github_pulls.check()
        assert github_pulls.step() is None and not GitHub.calls

        # The reviewer sees what approval does. The answer to the first attempt is lost.
        assert post(url, {"action": "propose", "revision": base, "change": "x", "description": "x\x00"}).status_code == 400
        first = propose("first.txt", description="Why:\r\n<b>needed</b>")
        shown = page("bob", "?review=" + first)
        assert "a pull request to main of team/sales is opened" in shown and "&lt;b&gt;needed" in shown and "Approve and open pull request" in shown
        approve(first)
        assert git_sender.send_one() is True and pull(first)["state"] == "waiting"
        assert "Being opened" in page()
        GitHub.lose_next_open = True
        assert github_pulls.step() is False
        row = pull(first)
        assert (row["state"], row["problem"], row["number"], row["attempts"]) == ("waiting", "github", None, 1) and 30 < row["wait"] <= 60
        assert "Another attempt follows" in page() and github_pulls.step() is None
        due(first)
        assert github_pulls.step() is True
        row = pull(first)
        assert (row["state"], row["number"], row["problem"], row["checks"], row["review"], row["changed"]) == ("open", 1, None, None, None, False)
        assert len(GitHub.pulls) == 1 and GitHub.pulls[0]["body"] == f"Why:\n<b>needed</b>\n\nReviewed workspace change {first}"
        assert GitHub.pulls[0]["title"] == "first.txt" and not any(name in json.dumps(GitHub.pulls) for name in ("alice", "bob"))
        assert git("--git-dir", dest, "log", "-1", "--format=%b", "tracepilot/" + first).startswith("Why:\n<b>needed</b>")
        assert f'href="https://github.com/{REPO}/pull/1"' in page()
        assert sum(path.endswith("/access_tokens") for _, path, _ in GitHub.calls) == 1
        with db() as c:
            assert c.execute("SELECT actor FROM workspace_audit WHERE action='git_pull_opened'").fetchall() == [{"actor": "bob"}]

        # Checks over several pages, a failing legacy status, and the latest decision of each insider.
        def check(name="success", status="completed"):
            return {"status": status, "conclusion": name if status == "completed" else None}

        def review(user, state, role="MEMBER"):
            return {"user": user and {"id": user}, "state": state, "author_association": role}

        def follow():
            due(first)
            assert github_pulls.step() is True
            return pull(first)
        GitHub.runs[:] = [check()] * 100 + [check(status="in_progress")]
        assert follow()["checks"] == "pending"
        GitHub.runs[:] = [check("skipped"), check("neutral")]
        assert follow()["checks"] == "success"
        GitHub.statuses[:] = ["failure"]
        assert follow()["checks"] == "failure"
        GitHub.statuses.clear()
        GitHub.reviews[:] = [review(1, "APPROVED", "NONE"), review(None, "APPROVED"), review(2, "COMMENTED")]
        assert follow()["review"] is None
        GitHub.reviews[:] = [review(1, "CHANGES_REQUESTED"), review(2, "APPROVED")]
        assert follow()["review"] == "changes_requested"
        GitHub.reviews += [review(1, "APPROVED"), review(1, "COMMENTED")]
        GitHub.pulls[0]["mergeable"] = False
        row = follow()
        assert row["review"] == "approved" and row["conflict"]
        GitHub.pulls[0]["mergeable"] = None
        assert follow()["conflict"]
        GitHub.pulls[0].update(mergeable=True, head={"ref": "tracepilot/" + first, "sha": base})
        row = follow()
        assert not row["conflict"] and row["changed"] and "Commits were added on GitHub" in page()

        # Quiet pull requests are read less often, until someone asks.
        with db() as c:
            c.execute("UPDATE git_pull_request SET changed_at=now()-interval '10 hours' WHERE proposal_id=%s", (first,))
        assert 3500 < follow()["wait"] < 3700
        assert post(url, {"action": "refresh", "id": first}).status_code == 303 and pull(first)["wait"] > 3000
        with db() as c:
            c.execute("UPDATE git_pull_request SET checked_at=now()-interval '1 minute' WHERE proposal_id=%s", (first,))
        assert post(url, {"action": "refresh", "id": first}).status_code == 303 and pull(first)["wait"] <= 0
        assert post(url, {"action": "refresh", "id": plain}).status_code == 404

        # A rate limit stops every request until it ends and does not count as an attempt.
        for headers in ({"Retry_After": "120"}, {"X_RateLimit_Remaining": "0", "X_RateLimit_Reset": str(int(time.time()) + 120)}):
            due(first)
            GitHub.answers.append((403, headers))
            assert github_pulls.step() is False
            row = pull(first)
            assert row["attempts"] == 0 and 100 < row["wait"] < 125 and row["state"] == "open" and row["problem"] == "github"
            due(first)
            count = len(GitHub.calls)
            assert github_pulls.step() is None and len(GitHub.calls) == count
            github_pulls._paused = float("-inf")
        # A revoked token is replaced. Moved repositories are not followed with the token.
        for code, headers in ((401, {}), (301, {"Location": "https://elsewhere.example/"})):
            due(first)
            GitHub.answers.append((code, headers))
            assert github_pulls.step() is False and pull(first)["state"] == "open"
        assert follow()["problem"] is None

        # Merged pull requests are final.
        GitHub.pulls[0].update(state="closed", merged=True)
        row = follow()
        assert row["state"] == "merged" and row["next_at"] is None and "<strong>Merged</strong>" in page() and github_pulls.step() is None

        # GitHub refuses a second one. A reviewer can try again, but not the author.
        second = propose("second.txt")
        approve(second)
        assert git_sender.send_one() is True
        with db() as c:
            c.execute("UPDATE git_pull_request SET base='gone' WHERE proposal_id=%s", (second,))
        assert github_pulls.step() is False
        row = pull(second)
        assert (row["state"], row["problem"], row["next_at"]) == ("failed", "refused", None) and github_pulls.step() is None
        assert 'value="open_pull"' not in page() and 'value="open_pull"' in page("bob")
        assert post(url, {"action": "open_pull", "id": second}).status_code == 403
        assert post(url, {"action": "open_pull", "id": second}, "bob").status_code == 303
        assert post(url, {"action": "open_pull", "id": second}, "bob").status_code == 409
        # Access that ended in the meantime stops it, before any request.
        with db() as c:
            c.execute("UPDATE git_pull_request SET base='main'")
            c.execute("UPDATE workspace_share SET role='editor' WHERE member_id='bob'")
        count = len(GitHub.calls)
        assert github_pulls.step() is False and pull(second)["problem"] == "access" and len(GitHub.calls) == count
        with db() as c:
            c.execute("UPDATE workspace_share SET role='admin' WHERE member_id='bob'")
        assert post(url, {"action": "open_pull", "id": second}, "bob").status_code == 303
        # A failing status request right after opening does not count as a refusal.
        with patch.object(github_pulls, "read", side_effect=github_pulls.Refused):
            assert github_pulls.step() is False
        assert pull(second)["state"] == "waiting" and len(GitHub.pulls) == 2
        due(second)
        # The process as deployed, for the branch and the pull request.
        third = propose("third.txt")
        approve(third)
        sent = run([sys.executable, "-m", "service.git_sender", "--once"], capture_output=True, text=True)
        assert sent.returncode == 0, sent.stderr
        assert pull(second)["number"] == 2 and pull(third)["number"] == 3
        fourth = propose("fourth.txt")
        approve(fourth)
        done = run([sys.executable, "scripts/publish-change.py", sid, fourth], capture_output=True, text=True)
        assert done.returncode == 0 and not done.stderr and pull(fourth)["number"] == 4, done.stderr
        # Two senders never take the same one, and a disconnected workspace is left alone.
        due(third)
        assert github_pulls.claim({sid: REPO}, None) and github_pulls.claim({sid: REPO}, None) is None
        due(third)
        os.environ["TRACEPILOT_GITHUB_REPOSITORIES"] = "{}"
        assert github_pulls.step() is None and page().count(f"https://github.com/{REPO}/pull/") == 4
    server.shutdown()
    print("Pull requests open once, follow GitHub within its limits and stop with lost access.")


if __name__ == "__main__":
    main()

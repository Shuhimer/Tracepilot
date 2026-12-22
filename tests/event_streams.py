"""The stream server as deployed: many streams, one shared query, limits, revocation and shutdown."""
import json
import os
import re
import signal
import socket
import subprocess
import sys
from threading import Thread
import time

import requests

from smoke import app, db

COUNT = int(os.getenv("STREAM_COUNT", "60"))
client = app.test_client()


class Reader(Thread):
    """Read one stream and remember when each status arrived."""

    def __init__(self, url, token):
        super().__init__(daemon=True)
        self.response = requests.get(url, headers=token, stream=True, timeout=30)
        self.rows, self.times, self.keepalives, self.error = [], [], 0, None
        self.start()

    def run(self):
        try:
            for line in self.response.iter_lines(chunk_size=1):
                if line.startswith(b"data: "):
                    self.rows.append(json.loads(line[6:]))
                    self.times.append(time.monotonic())
                self.keepalives += line == b": keepalive"
        except requests.RequestException as error:
            self.error = error


def until(check, seconds=10):
    end = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < end, "Timed out"
        time.sleep(.05)


def main():
    os.environ.update(TRACEPILOT_INTEGRATION_API="true", TRACEPILOT_PERSONAL_TOKENS="true", TRACEPILOT_API_REQUESTS_PER_MINUTE="100000",
                      TRACEPILOT_API_STREAMS=str(COUNT), TRACEPILOT_API_STREAMS_PER_TOKEN=str(COUNT - 5))

    def issue(space, label="first"):
        page = client.post("/settings/tokens", auth=("alice", "pw"), headers={"Origin": os.environ["PUBLIC_ORIGIN"]},
                           data={"action": "create", "workspace": str(space), "label": label, "days": "7"})
        return {"Authorization": "Bearer " + re.search(r"tp_[A-Za-z0-9_-]{43}", page.text)[0]}

    with db() as c:
        space, other = (c.execute("INSERT INTO personal_storage(owner_id) VALUES ('alice') RETURNING id").fetchone()["id"] for _ in range(2))
        runs = []
        for _ in range(COUNT):
            chat = c.execute("INSERT INTO analysis_session(owner_id,storage_id) VALUES ('alice',%s) RETURNING id", (space,)).fetchone()["id"]
            runs.append(c.execute("SELECT submit_analysis('alice',%s,gen_random_uuid(),'confidential') AS id", (chat,)).fetchone()["id"])
    first, second, foreign = issue(space), issue(space, "second"), issue(other)
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        address = "127.0.0.1:%s" % free.getsockname()[1]
    server = subprocess.Popen([sys.executable, "-m", "gunicorn", "-c", "python:service.stream_server", "--bind", address, "--log-level", "warning",
                               "service.app:app"])
    host = f"http://{address}"
    url = lambda run: f"{host}/api/v1/streams/runs/{run}"
    healthy = lambda: requests.get(host + "/health", timeout=5).status_code == 200
    readers = []
    try:
        for _ in range(100):
            try:
                assert healthy()
                break
            except requests.ConnectionError:
                time.sleep(.1)
        # Only streams are served here, and only with a token for the workspace.
        for path in ("/", "/api/v1/runs", "/sessions/x", "/internal/x", "/static/chat.css"):
            assert requests.get(host + path, headers=first, timeout=5).status_code == 404, path
        assert requests.get(url(runs[0]), auth=("alice", "pw"), timeout=5).status_code == 403
        assert requests.get(url(runs[0]), headers=foreign, timeout=5).status_code == 404

        started = time.monotonic()
        readers = [Reader(url(run), first if index < COUNT - 5 else second) for index, run in enumerate(runs)]
        assert all(reader.response.status_code == 200 for reader in readers)
        until(lambda: all(reader.rows for reader in readers))
        print(f"{COUNT} streams opened in {time.monotonic() - started:.1f} s")
        # Both limits. The server still answers others.
        for token in (first, second):
            refused = requests.get(url(runs[0]), headers=token, timeout=5)
            assert refused.status_code == 429 and refused.headers["Retry-After"] == "5"
        assert healthy()

        # All streams share the queries. Each query reads the tokens, which nothing else does now.
        def scans():
            time.sleep(1.2)
            with db() as c:
                return c.execute("""SELECT seq_scan+coalesce(idx_scan,0) AS total FROM pg_stat_user_tables
                    WHERE relname='personal_token'""").fetchone()["total"]
        before, measured = scans(), time.monotonic()
        time.sleep(4)
        used, measured = scans() - before, time.monotonic() - measured
        print(f"{used} token scans in {measured:.1f} seconds")
        # At most one scan for each of the two tokens every two seconds. Separate queries would need one for each stream.
        assert 1 <= used <= 2 * (measured / 2 + 2) < COUNT, used

        # A change reaches every reader of the run, and the others stay open and silent.
        with db() as c:
            c.execute("UPDATE analysis_run SET status='running' WHERE id=%s", (runs[0],))
        changed = time.monotonic()
        until(lambda: readers[0].rows[-1]["status"] == "running", 5)
        with db() as c:
            c.execute("UPDATE analysis_run SET status='succeeded',answer='confidential' WHERE id=%s", (runs[0],))
        readers[0].join(5)
        assert [row["status"] for row in readers[0].rows] == ["queued", "running", "succeeded"] and not readers[0].error
        assert all(reader.is_alive() for reader in readers[1:]) and "confidential" not in json.dumps(readers[0].rows)
        print(f"Changes arrived within {readers[0].times[1] - changed:.1f} s")
        # It freed a place.
        extra = requests.get(url(runs[1]), headers=first, stream=True, timeout=30)
        assert extra.status_code == 200 and requests.get(url(runs[1]), headers=first, timeout=5).status_code == 429
        # A client that vanishes gives it back after the next keepalives.
        extra.close()

        # Revoking a token ends its streams only.
        with db() as c:
            c.execute("DELETE FROM personal_token WHERE label='second'")
        for reader in readers[-5:]:
            reader.join(5)
            assert not reader.is_alive() and not reader.error
        assert all(reader.is_alive() for reader in readers[1:-5])
        # Streams outlive those of a web process, and show that they are alive.
        until(lambda: time.monotonic() - started > 17 and all(reader.keepalives for reader in readers[1:-5]), 25)

        replaced = []
        until(lambda: time.sleep(1) or replaced.append(requests.get(url(runs[1]), headers=first, stream=True, timeout=30)) or replaced[-1].ok, 25)

        with open(f"/proc/{server.pid}/task/{server.pid}/children") as children:
            worker = children.read().split()[0]
        with open(f"/proc/{worker}/stat") as stat:
            used = sum(map(int, stat.read().rsplit(")", 1)[1].split()[11:13])) / os.sysconf("SC_CLK_TCK")
        print(f"CPU: {used:.1f} s in {time.monotonic() - started:.0f} s")
        with open(f"/proc/{worker}/status") as status:
            print("Worker memory:", next(line for line in status if line.startswith("VmRSS")).split(maxsplit=1)[1].strip())

        # A stopping server ends its streams properly, so clients connect to the next one.
        stopping = time.monotonic()
        server.send_signal(signal.SIGTERM)
        assert server.wait(12) == 0
        for reader in readers[1:-5]:
            reader.join(2)
            assert not reader.is_alive() and not reader.error, reader.error
        print(f"Stopped in {time.monotonic() - stopping:.1f} s")
    finally:
        if server.poll() is None:
            server.kill()
            server.wait()
    print("The stream server shares one query, keeps its limits and ends streams on revocation and shutdown.")


if __name__ == "__main__":
    main()

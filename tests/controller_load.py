"""100 queued runs and an account provider that needs 5 seconds for each answer."""
import os
from threading import Thread
import time
from unittest.mock import Mock, patch
from uuid import uuid4

from runtime_capacity import Cluster, set_limits
from service import account_status, controller, schedules, schedules
from service.app import db

SLOTS, OWNERS = 20, 40


def main():
    with db() as c:
        set_limits(c, SLOTS, 900, 60)
        for number in range(100):
            owner = f"user-{number % OWNERS}"
            space = c.execute("INSERT INTO personal_storage(owner_id) VALUES (%s) RETURNING id", (owner,)).fetchone()["id"]
            chat = c.execute("INSERT INTO analysis_session(owner_id,storage_id) VALUES (%s,%s) RETURNING id", (owner, space)).fetchone()["id"]
            c.execute("SELECT submit_analysis(%s,%s,%s,'load')", (owner, chat, uuid4()))
            if number < 30:
                c.execute("""INSERT INTO chat_schedule(session_id,linked_session,storage_id,owner_id,prompt,local_time,zone,next_at)
                    VALUES (%s,%s,%s,%s,'scheduled','12:00','UTC',now()-interval '1 minute')""", (chat, chat, space, owner))
    disabled = {"user-0"}
    delay = [5]

    def slow(owner):
        time.sleep(delay[0])
        return "DISABLED" if owner in disabled else "ACTIVE"

    longest, stop = [0.0], []

    def file_work():
        """What an upload needs: every workspace lock, without waiting."""
        while not stop:
            started = time.monotonic()
            with db() as c:
                c.execute("SELECT id FROM personal_storage ORDER BY id FOR UPDATE").fetchall()
            longest[0] = max(longest[0], time.monotonic()-started)
            time.sleep(0.02)

    def count(status):
        with db() as c:
            return c.execute("SELECT count(*) AS n FROM analysis_run WHERE status=%s", (status,)).fetchone()["n"]

    os.environ[account_status.VARIABLE] = "authority:factory"
    cluster = Cluster()
    removed = []
    cluster.delete_namespaced_job = lambda name, *args, **kwargs: removed.append(name)
    core = Mock()
    core.list_namespaced_pod.return_value.items = []
    with patch.dict("sys.modules", {"authority": Mock(factory=lambda: Mock(status=slow, spec=["status"]))}):
        worker = Thread(target=file_work)
        worker.start()
        try:
            started = time.monotonic()
            controller.tick(core, cluster)
            first = time.monotonic()-started
        finally:
            stop.append(True)
            worker.join()
        assert count("running") == SLOTS and len(cluster.jobs) == SLOTS, count("running")
        assert longest[0] < 2, f"file work waited {longest[0]:.1f} s"
        assert first < 40, f"one loop took {first:.1f} s"
        # Schedules whose workspace was busy at that moment wait for the next loop.
        schedules.tick()
        with db() as c:
            assert c.execute("SELECT count(*) AS n FROM chat_schedule WHERE next_at<=now()").fetchone()["n"] == 0
            assert c.execute("SELECT count(*) AS n FROM chat_schedule WHERE alert='disabled'").fetchone()["n"] == 1
            # The blocked owner never ran, and slots were shared between owners.
            owners = [row["owner_id"] for row in c.execute("""SELECT a.owner_id FROM analysis_run r
                JOIN analysis_session a ON a.id=r.session_id WHERE r.status='running'""")]
            assert "user-0" not in owners and len(set(owners)) == SLOTS
            assert not c.execute("""SELECT 1 FROM analysis_run r JOIN analysis_session a ON a.id=r.session_id
                WHERE a.owner_id='user-0' AND r.status='queued'""").fetchone()
            # Finished work frees its slots, which the next loop fills again.
            c.execute("UPDATE analysis_run SET status='failed' WHERE status='running'")
        delay[0] = 0.1
        controller.tick(core, cluster)
        assert count("running") == SLOTS

        # A provider that misses the deadline blocks new work but does not stop the loop.
        delay[0] = 1
        account_status._recent.clear()
        started = time.monotonic()
        assert account_status.statuses(["late"], timeout=0.2) == {"late": "UNKNOWN"} and time.monotonic()-started < 0.9
        time.sleep(1.1)
        assert account_status.statuses(["late"], max_age=15, timeout=0.2) == {"late": "ACTIVE"}

        # A disabled account is stopped after the short reuse period.
        delay[0] = 0
        running = owners_running()
        disabled.add(running)
        account_status._recent.clear()
        controller.tick(core, cluster)
        with db() as c:
            assert not c.execute("""SELECT 1 FROM analysis_run r JOIN analysis_session a ON a.id=r.session_id
                WHERE a.owner_id=%s AND r.status='running' AND NOT (r.cancel_requested AND r.access_revoked)""", (running,)).fetchone()
        assert removed
    print(f"100 queued runs with a 5 s provider: {SLOTS} slots filled in one loop ({first:.0f} s), longest lock wait {longest[0]*1000:.0f} ms.")


def owners_running():
    with db() as c:
        return c.execute("""SELECT a.owner_id FROM analysis_run r JOIN analysis_session a ON a.id=r.session_id
            WHERE r.status='running' ORDER BY r.id LIMIT 1""").fetchone()["owner_id"]


if __name__ == "__main__":
    main()

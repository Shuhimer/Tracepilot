"""Measure a synthetic database upgrade and rollback on an isolated test server.

No deployed source is accepted. PostgreSQL TEMPLATE copies serve as same-cluster
snapshots of generated fixtures. Rehearse real archive restores independently.
"""
from contextlib import ExitStack
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import perf_counter
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

ROOT = Path(__file__).resolve().parents[1]
FILES = sorted((ROOT / "db").glob("[0-9]*.sql"))
BASE = 36


def millis(start):
    return round((perf_counter() - start) * 1000, 2)


def migrate(c, files):
    """Keep the same transaction and ledger as service.migrate."""
    c.execute("SELECT pg_advisory_xact_lock(51983418)")
    c.execute("CREATE TABLE IF NOT EXISTS schema_migrations (name text PRIMARY KEY)")
    timings = {}
    for path in files:
        start = perf_counter()
        c.execute(path.read_text().strip().removeprefix("BEGIN;").removesuffix("COMMIT;"))
        c.execute("INSERT INTO schema_migrations VALUES (%s)", (path.name,))
        timings[path.name] = millis(start)
    return timings


def seed(dsn, root):
    data = b"period,sales\nQ1,250\nQ2,360\n"
    key = uuid4()
    with psycopg.connect(dsn) as c:
        migrate(c, [p for p in FILES if int(p.name[:3]) <= BASE])
        space = c.execute("INSERT INTO personal_storage(owner_id) VALUES ('fixture') RETURNING id").fetchone()[0]
        c.execute("INSERT INTO workspace_share VALUES (%s,'reader','viewer')", (space,))
        c.execute("INSERT INTO workspace_blob_name VALUES (%s,%s,'sample.csv')", (space,key))
        c.execute("INSERT INTO workspace_file VALUES (%s,'sample.csv',%s,NULL,%s)", (space,key,len(data)))
        chat = c.execute("""INSERT INTO analysis_session(owner_id,storage_id)
                            VALUES ('fixture',%s) RETURNING id""", (space,)).fetchone()[0]
        rid = c.execute("SELECT submit_analysis('fixture',%s,%s,'test')", (chat,uuid4())).fetchone()[0]
        c.execute("SELECT id FROM claim_analysis()")
        c.execute("""INSERT INTO model_call_usage(run_id,call_number,model_connection,model_id,prompt_tokens,cached_tokens)
                     VALUES (%s,1,'default','fixture',12,3)""", (rid,))
        c.execute("UPDATE analysis_run SET status='succeeded' WHERE id=%s", (rid,))
    path = root / "spaces" / str(space) / str(key)
    path.parent.mkdir(parents=True)
    path.write_bytes(data)
    return rid, sha256(data).hexdigest()


def verify(dsn, root, version, rid, checksum):
    with psycopg.connect(dsn) as c:
        expected = [(p.name,) for p in FILES if int(p.name[:3]) <= version]
        if c.execute("SELECT name FROM schema_migrations ORDER BY name").fetchall() != expected:
            raise RuntimeError("Unexpected migration ledger")
        row = c.execute("""SELECT f.storage_id, f.blob, f.size_bytes FROM workspace_file f
            JOIN workspace_access w ON w.storage_id=f.storage_id
            JOIN analysis_run r ON r.storage_id=f.storage_id
            WHERE w.member_id='reader' AND w.role='viewer' AND f.path='sample.csv'
              AND r.id=%s AND r.status='succeeded'""", (rid,)).fetchone()
        if not row:
            raise RuntimeError("Missing fixture or read grant")
        data = (root / "spaces" / str(row[0]) / str(row[1])).read_bytes()
        if len(data) != row[2] or sha256(data).hexdigest() != checksum:
            raise RuntimeError("Restored file does not match its manifest")
        if version > BASE:
            if c.execute("SELECT runs,prompt_tokens,cached_tokens FROM usage_daily").fetchall() != [(1,12,3)]:
                raise RuntimeError("Usage backfill did not match source records")
        elif c.execute("SELECT to_regclass('usage_totals')").fetchone()[0] is not None:
            raise RuntimeError("Upgraded data leaked into the rollback copy")


def upgrade(dsn, report):
    # A separate observer samples blockers even when a migration statement waits.
    done = Event()
    ready = Event()
    errors = []
    stats = dict(samples=0, maximum_blockers=0, blocked_samples=0, peak_relation_locks=0)
    with psycopg.connect(dsn) as c, psycopg.connect(dsn, autocommit=True) as observer:
        c.execute("SET LOCAL lock_timeout='5s'")
        pid = c.info.backend_pid

        def sample():
            try:
                while True:
                    blockers, held = observer.execute("""SELECT cardinality(pg_blocking_pids(%s)),
                        count(*) FILTER (WHERE granted AND locktype='relation') FROM pg_locks WHERE pid=%s""",
                        (pid,pid)).fetchone()
                    stats["samples"] += 1
                    stats["maximum_blockers"] = max(stats["maximum_blockers"], blockers)
                    stats["blocked_samples"] += int(blockers > 0)
                    stats["peak_relation_locks"] = max(stats["peak_relation_locks"], held)
                    ready.set()
                    if done.wait(.01):
                        return
            except Exception as exc:
                errors.append(exc)
                ready.set()

        thread = Thread(target=sample)
        thread.start()
        try:
            ready.wait()
            start = perf_counter()
            report["migration_ms"] = migrate(c, [p for p in FILES if int(p.name[:3]) > BASE])
            c.commit()
            report["upgrade_ms"] = millis(start)
        finally:
            done.set()
            thread.join()
        if errors:
            raise errors[0]
    report["locks"] = stats
    # The release entry point must now be safe to run again.
    subprocess.run([sys.executable, "-m", "service.migrate"], check=True, cwd=ROOT,
                   env=dict(os.environ, DATABASE_URL=dsn, PYTHONPATH=str(ROOT)))


def main():
    server = os.getenv("DATABASE_SERVER")
    if not server:
        raise SystemExit("Set DATABASE_SERVER to an isolated PostgreSQL test server with CREATEDB.")
    latest = int(FILES[-1].name[:3])
    report = {"synthetic": True, "from": BASE, "to": latest, "method": "postgres_template"}
    with psycopg.connect(server, autocommit=True) as admin, ExitStack() as stack:
        report["postgres"] = admin.info.server_version
        root = Path(stack.enter_context(TemporaryDirectory()))

        def create(template):
            name = "tracepilot_rehearsal_" + uuid4().hex
            ident = sql.Identifier(name)
            admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(ident, sql.Identifier(template)))
            stack.callback(admin.execute, sql.SQL("DROP DATABASE {} WITH (FORCE)").format(ident))
            return name, make_conninfo(server, dbname=name)

        source, dsn = create("template0")
        rid, checksum = seed(dsn, root / "live")
        verify(dsn, root / "live", BASE, rid, checksum)
        start = perf_counter()
        backup, _ = create(source)
        shutil.copytree(root / "live", root / "backup")
        report["snapshot_ms"] = millis(start)
        upgrade(dsn,report)
        verify(dsn, root / "live", latest, rid, checksum)
        start = perf_counter()
        _, restored = create(backup)
        shutil.copytree(root / "backup", root / "restored")
        verify(restored, root / "restored", BASE, rid, checksum)
        report["restore_and_verify_ms"] = millis(start)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()

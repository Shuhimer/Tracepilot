"""Upgrade populated 035 and 044 installations in an isolated PostgreSQL schema."""
from pathlib import Path
from time import perf_counter
from uuid import uuid4

from psycopg import sql
from service.db import db


def main():
    with db() as c:
        schema = sql.Identifier("upgrade_" + uuid4().hex)
        c.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
        c.execute(sql.SQL("SET LOCAL search_path TO {}").format(schema))
        files = sorted(Path("db").glob("[0-9]*.sql"))
        def apply(low, high):
            for path in files:
                if low <= int(path.name[:3]) <= high:
                    started = perf_counter()
                    c.execute(path.read_text().strip().removeprefix("BEGIN;").removesuffix("COMMIT;"))
                    if low > 1:
                        print(f"{path.name} {(perf_counter() - started) * 1000:.1f} ms")
        apply(1, 35)
        space = c.execute("INSERT INTO personal_storage(owner_id) VALUES ('alice') RETURNING id").fetchone()["id"]
        chat = c.execute("INSERT INTO analysis_session(owner_id,storage_id) VALUES ('alice',%s) RETURNING id",
                         (space,)).fetchone()["id"]
        rid = c.execute("SELECT submit_analysis('alice',%s,gen_random_uuid(),'test') AS id", (chat,)).fetchone()["id"]
        c.execute("SELECT id FROM claim_analysis()")
        c.execute("""INSERT INTO model_call_usage(run_id,call_number,model_connection,model_id,prompt_tokens,cached_tokens)
                     VALUES (%s,1,'default','test-model',123,45)""", (rid,))
        c.execute("""UPDATE analysis_run SET status='succeeded',interaction='{"question":"Continue?"}'
                     WHERE id=%s""", (rid,))
        c.execute("SET CONSTRAINTS ALL IMMEDIATE")
        started = perf_counter()
        apply(36, 44)
        assert c.execute("SELECT shared_at FROM authorized_session WHERE id=%s", (chat,)).fetchone()["shared_at"] is None
        c.execute("""INSERT INTO chat_schedule(session_id,prompt,local_time,zone,next_at)
                     VALUES (%s,'Run weekly','12:30','UTC',now())""", (chat,))
        latest = int(files[-1].name[:3])
        apply(45, latest)
        assert c.execute("SELECT owner_id,storage_id,linked_session FROM active_schedule").fetchall() == [
            dict(owner_id="alice", storage_id=space, linked_session=chat)]
        print(f"Upgrade fixture elapsed {perf_counter() - started:.3f}s")

        expected = dict(runs=1, calls=1, prompt_tokens=123, cached_tokens=45, missing_usage=1)
        totals = "SELECT runs,calls,prompt_tokens,cached_tokens,missing_usage FROM usage_daily"
        assert c.execute(totals).fetchall() == [expected]
        assert c.execute("SELECT run_id FROM run_notice").fetchone()["run_id"] == rid
        assert not c.execute("SELECT 1 FROM webhook_destination").fetchone()
        assert not c.execute("SELECT 1 FROM usage_policy").fetchone()
        c.execute("DELETE FROM analysis_session WHERE id=%s", (chat,))
        assert not c.execute("SELECT 1 FROM chat_schedule").fetchone()
        assert not c.execute("SELECT 1 FROM run_notice").fetchone()
        assert c.execute(totals).fetchall() == [expected]
        c.rollback()
    print(f"Populated migration 035 via 044 to {latest:03d}, backfill and retention passed.")


if __name__ == "__main__":
    main()

"""Upgrade a populated 037 installation in an isolated PostgreSQL schema."""
from pathlib import Path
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
                    c.execute(path.read_text().strip().removeprefix("BEGIN;").removesuffix("COMMIT;"))
        apply(1, 37)
        space = c.execute("INSERT INTO personal_storage(owner_id) VALUES ('alice') RETURNING id").fetchone()["id"]
        chat = c.execute("INSERT INTO analysis_session(owner_id,storage_id) VALUES ('alice',%s) RETURNING id",
                         (space,)).fetchone()["id"]
        rid = c.execute("SELECT submit_analysis('alice',%s,gen_random_uuid(),'test') AS id", (chat,)).fetchone()["id"]
        c.execute("SELECT id FROM claim_analysis()")
        c.execute("""INSERT INTO model_call_usage(run_id,call_number,model_connection,model_id,prompt_tokens,cached_tokens)
                     VALUES (%s,1,'default','test-model',123,45)""", (rid,))
        c.execute("""UPDATE analysis_run SET status='succeeded',interaction='{"question":"Continue?"}'
                     WHERE id=%s""", (rid,))
        apply(38, 44)
        expected = dict(runs=1, calls=1, prompt_tokens=123, cached_tokens=45, missing_usage=1)
        totals = "SELECT runs,calls,prompt_tokens,cached_tokens,missing_usage FROM usage_daily"
        assert c.execute(totals).fetchall() == [expected]
        assert c.execute("SELECT run_id FROM run_notice").fetchone()["run_id"] == rid
        assert not c.execute("SELECT 1 FROM webhook_destination").fetchone()
        assert not c.execute("SELECT 1 FROM usage_policy").fetchone()
        c.execute("DELETE FROM analysis_session WHERE id=%s", (chat,))
        assert not c.execute("SELECT 1 FROM run_notice").fetchone()
        assert c.execute(totals).fetchall() == [expected]
        c.rollback()
    print("Populated migration 037 to 044, backfill and retention passed.")


if __name__ == "__main__":
    main()

"""Organization snapshot CLI and admission against a dedicated, migrated database."""

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from usage import claim, db, reason, submit


def main():
    with TemporaryDirectory() as directory:
        path = Path(directory) / "snapshot.json"

        def sync(groups, *, apply=True, invalid=False):
            path.write_text(json.dumps({"organizations": groups}), encoding="utf-8")
            command = [sys.executable, "scripts/sync-organizations.py", str(path)]
            result = subprocess.run(command + (["--apply"] if apply else []), text=True, capture_output=True)
            assert result.returncode == (2 if invalid else 0), result.stderr

        finance = dict(id="재무", members=["alice", "bob"], max_running=1)
        sync([finance], apply=False)
        with db() as c:
            assert c.execute("SELECT count(*) AS n FROM organization_member").fetchone()["n"] == 0
            first, _, alice = submit(c, "alice")
        with db() as c:
            second, _, bob = submit(c, "bob")
        sync([finance])
        for invalid in ([finance, dict(finance, id="other")], [dict(finance, max_running=True)],
                        [dict(finance, members=[" bob"])], [dict(finance, monthly_run=20)]):
            sync(invalid, invalid=True)
        with db() as c:
            assert claim(c) == alice
            assert reason(c, "bob", second) == "organization_concurrency"
            assert claim(c) is None
            third, _, unrelated = submit(c, "outside")
            assert claim(c) == unrelated
            c.execute("UPDATE analysis_run SET status='failed' WHERE id=%s", (alice,))
            assert reason(c, "bob", second) is None
        sync([dict(finance, monthly_runs=1)])
        with db() as c:
            assert claim(c) is None
            assert reason(c, "bob", second) == "organization_monthly"
            c.execute("""INSERT INTO usage_totals(day,owner_id,storage_id,model_id,prompt_tokens,output_tokens)
                VALUES ((now() AT TIME ZONE 'UTC')::date,'alice',%s,'test',7,3)""", (first,))
        sync([dict(finance, monthly_tokens=10)])
        with db() as c:
            assert reason(c, "bob", second) == "organization_monthly"
            c.execute("INSERT INTO usage_policy(scope,subject,monthly_runs) VALUES ('user','bob',0)")
            assert reason(c, "bob", second) == "user_monthly"
            c.execute("DELETE FROM usage_policy WHERE subject='bob'")
        sync([dict(finance, members=["bob"], monthly_tokens=10)])
        with db() as c:
            assert claim(c) == bob
        sync([])
        with db() as c:
            assert reason(c, "bob", second) is None
            assert c.execute("SELECT count(*) AS n FROM organization_quota").fetchone()["n"] == 0
    print("Organization snapshot validation, quota gates, policy precedence and removal passed.")


if __name__ == "__main__":
    main()

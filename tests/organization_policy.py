"""Site directory sync, resource snapshots and local calendar accounting."""
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from psycopg.errors import InvalidParameterValue
from psycopg.types.json import Jsonb

from smoke import app, db
from usage import submit
from service import catalog


def sync():
    with TemporaryDirectory() as folder:
        provider = Path(folder) / "directory_stub.py"

        def invoke(data, success):
            provider.write_text(f"class Provider:\n    def snapshot(self): return {data!r}\n", encoding="utf-8")
            proc = subprocess.run([sys.executable, "scripts/sync-organizations.py", "--provider",
                                   "directory_stub:Provider", "--apply"], text=True, capture_output=True,
                                  env=dict(os.environ, PYTHONPATH=folder, PYTHONDONTWRITEBYTECODE="1"))
            assert proc.returncode == (0 if success else 2), proc.stderr

        group = dict(id="ops", members=["alice"], monthly_zone="Asia/Seoul",
                     allowed=dict(models=["small"], profiles=["approved"], servers=[],
                                  agents=["reviewer"], packages=[]))
        invoke(dict(organizations=[group]), True)
        invoke(dict(organizations=[]), False)
        invoke(dict(organizations=[dict(group, monthly_zone="unknown/bad")]), False)
        invoke(dict(organizations=[dict(group, allowed={"agents": "all"})]), False)


def main():
    with db() as c:
        storage, sid, queued = submit(c, "alice")
        for identifier in ("approved", "denied"):
            c.execute("""INSERT INTO runtime_profile(id,name,cpu_millis,memory_mib,temporary_mib,timeout_seconds)
                VALUES (%s,%s,1000,512,1024,300)""", (identifier, identifier))
    sync()
    with db() as c:
        assert c.execute("SELECT status FROM analysis_run WHERE id=%s", (queued,)).fetchone()["status"] == "failed"
        labels, _ = catalog.available(c, "alice")
        assert not labels["default_allowed"] and not labels["servers"]
        valid = dict(model="small", runtime_profile="approved", agents=["reviewer"], servers=[])
        for invalid in (dict(model=""), dict(runtime_profile="denied"), dict(agents=["other"]),
                        dict(servers=["bad"]), dict(packages=["bad"])):
            c.execute("UPDATE analysis_session SET tool_settings=%s WHERE id=%s", (Jsonb(valid | invalid), sid))
            try:
                with c.transaction():
                    c.execute("SELECT submit_analysis('alice',%s,gen_random_uuid(),'blocked')", (sid,))
            except InvalidParameterValue as exc:
                assert exc.diag.message_primary == "organization policy"
            else:
                raise AssertionError(invalid)
        c.execute("UPDATE analysis_session SET tool_settings=%s WHERE id=%s", (Jsonb(valid), sid))
        for instant in ("2026-03-31 14:59Z", "2026-03-31 15:00Z", "2026-04-30 15:00Z"):
            rid = c.execute("""INSERT INTO analysis_run(session_id,storage_id,request_key,prompt,status,started_at)
                VALUES (%s,%s,gen_random_uuid(),'ok','running',%s) RETURNING id""",
                (sid,storage,instant)).fetchone()["id"]
            c.execute("""INSERT INTO model_call_usage(run_id,call_number,model_connection,model_id,prompt_tokens,started_at)
                         VALUES (%s,1,'default','small',5,%s)""", (rid,instant))
            c.execute("UPDATE model_call_usage SET output_tokens=4 WHERE run_id=%s", (rid,))
            c.execute("UPDATE analysis_run SET status='succeeded' WHERE id=%s", (rid,))
        c.execute("DELETE FROM analysis_session WHERE id=%s", (sid,))
        for zone, month, count in [("UTC",3,2), ("Asia/Seoul",3,1), ("Asia/Seoul",4,1),
                                   ("Asia/Seoul",5,1), ("America/New_York",4,1)]:
            totals = c.execute("SELECT * FROM organization_totals('ops',%s,%s)",
                               (zone, f"2026-{month:02}-15 00:00Z")).fetchone()
            assert totals == dict(runs=count, tokens=9*count), (zone,month,totals)
    profiles = app.test_client().get("/runtime-profiles", auth=("alice","pw")).json["profiles"]
    assert [p["id"] for p in profiles] == ["approved"]
    print("Directory adapter, organization resource grants and monthly zones passed.")


if __name__ == "__main__":
    main()

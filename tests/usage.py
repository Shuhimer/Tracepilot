"""Usage accounting, monthly gates and concurrency on a migrated test DB."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from uuid import uuid4

from smoke import app, db
from run_lifecycle import status
from service.model_usage import StreamUsage
from service.runtime_metrics import accumulate


def parsing():
    observer = StreamUsage()
    observer.feed(b'data: {"usage":{"prompt_tokens":20,"completion_tok')
    observer.feed(b'ens":0,"prompt_tokens_details":{"cached_tokens":4}}}')
    observer.finish()
    assert (observer.prompt_tokens,observer.cached_tokens,observer.output_tokens) == (20,4,0)
    observer = StreamUsage()
    observer.feed_json(b'{"usage":{"input_tokens":13,')
    observer.feed_json(b'"output_tokens":17}}')
    observer.finish()
    assert (observer.prompt_tokens,observer.output_tokens) == (13,17)
    observer = StreamUsage()
    observer.feed(b'data: {"usage":{"completion_tokens":-1}}\n')
    observer.finish()
    assert observer.output_tokens is None


def submit(c, owner, storage=None):
    if storage is None:
        storage = c.execute("INSERT INTO personal_storage(owner_id) VALUES (%s) RETURNING id",(owner,)).fetchone()["id"]
    session = c.execute("INSERT INTO analysis_session(owner_id,storage_id) VALUES (%s,%s) RETURNING id",
                        (owner,storage)).fetchone()["id"]
    run = c.execute("SELECT submit_analysis(%s,%s,%s,'prompt') AS id",(owner,session,uuid4())).fetchone()["id"]
    return storage,session,run


def reason(c, owner, storage):
    return c.execute("SELECT usage_block_reason(%s,%s) AS reason",(owner,storage)).fetchone()["reason"]


def claim(c):
    row = c.execute("SELECT id FROM claim_analysis()").fetchone()
    return row and row["id"]


def admission():
    with db() as c:
        storage,session,run = submit(c,"alice")
        c.execute("INSERT INTO usage_policy(scope,subject,monthly_runs) VALUES ('user','alice',0)")
        c.execute("INSERT INTO workspace_share VALUES (%s,'bob','editor')",(storage,))
        _,_,other = submit(c,"bob",storage)
        assert reason(c,"alice",storage) == "user_monthly"
    blocked = status(app.test_client(),session,run,"queued","user_monthly")
    assert blocked["ahead"] == 0
    with db() as c:
        assert claim(c) == other
        c.execute("UPDATE analysis_run SET status='failed' WHERE id=%s",(other,))
        c.execute("DELETE FROM usage_policy")
        c.execute("INSERT INTO usage_policy(scope,subject,monthly_runs) VALUES ('workspace',%s,1)",(str(storage),))
        assert claim(c) is None and reason(c,"alice",storage) == "workspace_monthly"
        c.execute("UPDATE usage_policy SET monthly_runs=2")
        assert claim(c) == run and reason(c,"alice",storage) == "workspace_monthly"

        c.execute("""INSERT INTO model_call_usage(run_id,call_number,model_connection,model_id)
                     VALUES (%s,1,'default','first'),(%s,2,'personal','second')""",(run,run))
        for _ in range(2):
            c.execute("""UPDATE model_call_usage SET output_tokens=17,prompt_tokens=13,cached_tokens=4
                         WHERE run_id=%s AND call_number=1""",(run,))
        c.execute("UPDATE analysis_run SET started_at=now()-interval '2 minutes' WHERE id=%s",(run,))
        sample = c.execute("SELECT now()-interval '40 seconds' AS stamp").fetchone()["stamp"]
        for ts in (sample,sample,sample+timedelta(seconds=10)):
            accumulate(c,(run,ts,250,100))
        c.execute("UPDATE analysis_run SET status='succeeded',finished_at=now() WHERE id=%s",(run,))
        c.execute("UPDATE analysis_run SET status='succeeded' WHERE id=%s",(run,))
        c.execute("DELETE FROM analysis_session WHERE id=%s",(session,))
        rows = c.execute("SELECT * FROM usage_daily WHERE owner_id='alice' ORDER BY model_id").fetchall()
        first = next(r for r in rows if r["model_id"] == "first" and r["calls"])
        second = next(r for r in rows if r["model_id"] == "second")
        # The fixture's simulated two-minute execution can cross midnight.
        duration = next(r for r in rows if r["runs"])
        assert duration["model_id"] == "first" and duration["run_seconds"] == 120
        assert first["calls"] == 1 and sum(r["runs"] for r in rows) == 1
        assert (first["prompt_tokens"],first["output_tokens"],first["missing_usage"]) == (13,17,0)
        assert (duration["sampled_seconds"],duration["cpu_seconds"],duration["memory_mib_seconds"]) == (40,10,4000)
        assert (second["runs"],second["missing_usage"]) == (0,1)
        c.execute("DELETE FROM usage_policy")
        c.execute("INSERT INTO usage_policy(scope,subject,monthly_tokens) VALUES ('user','alice',30)")
        assert reason(c,"alice",storage) == "user_monthly"
        c.execute("UPDATE usage_policy SET monthly_tokens=31")
        assert reason(c,"alice",storage) is None
        c.execute("UPDATE usage_totals SET day=day-40")
        c.execute("UPDATE usage_policy SET monthly_tokens=1")
        assert reason(c,"alice",storage) is None


def concurrent():
    with db() as c:
        c.execute("INSERT INTO usage_policy(scope,subject,max_running) VALUES ('user','bob',1)")
        jobs = [submit(c,"bob") for _ in range(2)]
    barrier = Barrier(2)

    def reserve():
        with db() as c:
            barrier.wait(timeout=10)
            return claim(c)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [f.result(timeout=15) for f in [pool.submit(reserve),pool.submit(reserve)]]
    assert results.count(None) == 1,results
    with db() as c:
        assert reason(c,"bob",jobs[0][0]) == "user_concurrency"
        c.execute("UPDATE analysis_run SET status='canceled' WHERE status='running'")
        assert claim(c) in {r for _,_,r in jobs}


if __name__ == "__main__":
    parsing()
    admission()
    concurrent()
    print("Usage history, sample integration, token accounting and atomic quota admission passed.")

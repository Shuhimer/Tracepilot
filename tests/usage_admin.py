"""Usage reporting, limits and access record cleanup on an isolated migrated DB."""
import csv
import io
import os
from uuid import uuid4

from smoke import app, db


def main():
    client = app.test_client()
    admin = ("operator", "pw")
    url = "/admin/usage"

    def save(**fields):
        return client.post(url, auth=admin, headers={"Origin": os.environ["PUBLIC_ORIGIN"]}, data=fields)

    assert client.get(url, auth=("alice", "pw")).status_code == 403
    assert client.get(url+"?format=csv", auth=("bob", "pw")).status_code == 403
    assert client.post(url, auth=("alice", "pw"), headers={"Origin": os.environ["PUBLIC_ORIGIN"]}).status_code == 403
    assert client.post(url, auth=admin).status_code == 403
    assert client.get(url, auth=admin).status_code == 200
    with db() as c:
        sid = c.execute("INSERT INTO personal_storage(owner_id,name) VALUES ('alice','=Revenue') RETURNING id").fetchone()["id"]
        for model in ("Model-A", "Model-B"):
            c.execute("""INSERT INTO usage_totals(day,owner_id,storage_id,model_id,runs,calls,prompt_tokens,
                         output_tokens,run_seconds) VALUES ('2026-04-10','alice',%s,%s,3,4,1024,32,2.5)""", (sid,model))
        c.execute("""INSERT INTO workspace_audit(storage_id,workspace_name,actor,action,created_at)
            VALUES (%s,'Revenue','alice','renamed',now()-interval '91 days'),
                   (%s,'Revenue','alice','renamed',now())""",(sid,sid))
        assert c.execute("SELECT prune_workspace_audit() AS n").fetchone()["n"] == 0

    dates = "?start=2026-04-10&end=2026-04-10"
    for query in ("?start=not-a-date", "?group=other", "?start=2026-04-11&end=2026-04-10"):
        assert client.get(url+query, auth=admin).status_code == 400
    page = client.get(url+dates+"&q=model-b", auth=admin)
    assert "Model-B" in page.text and "Model-A" not in page.text
    assert "Model-B" not in client.get(url+"?start=2026-04-11&end=2026-04-12", auth=admin).text
    export = client.get(url+dates+"&format=csv&group=workspace", auth=admin)
    records = list(csv.DictReader(io.StringIO(export.text)))
    assert len(records) == 1 and records[0]["workspace_name"] == "'=Revenue"
    assert records[0]["runs"] == "6" and records[0]["prompt_tokens"] == "2048"
    policy = dict(action="create",scope="user",subject="alice",monthly_runs="2",monthly_tokens="",max_running="1")
    assert save(revision=0, **{**policy, "monthly_runs": "-1"}).status_code == 400
    assert save(revision=0, **policy).status_code == 303
    assert save(revision=0, **policy).status_code == 409
    assert save(revision=1, **policy).status_code == 409
    policy.update(action="update",monthly_runs="0")
    assert save(revision=1, **policy).status_code == 303
    assert save(revision=2,scope="workspace",subject=str(uuid4()),action="create",
                monthly_runs="",monthly_tokens="500").status_code == 404
    assert save(revision=2,scope="workspace",subject=str(sid),action="create",
                monthly_runs="",monthly_tokens="500").status_code == 303
    assert client.get(url,auth=admin).status_code == 200
    with db() as c:
        assert c.execute("SELECT usage_block_reason('alice',%s) AS reason", (sid,)).fetchone()["reason"] == "user_monthly"
    assert save(revision=3,scope="user",subject="alice",action="remove").status_code == 303
    assert save(revision=4,action="retention",days="90").status_code == 400
    assert save(revision=4,action="retention",days="90",confirm="1").status_code == 303
    with db() as c:
        assert c.execute("SELECT prune_workspace_audit() AS n").fetchone()["n"] == 1
        assert c.execute("SELECT count(*) AS n FROM workspace_audit").fetchone()["n"] == 1
    assert save(revision=5,action="retention",days="0").status_code == 303
    print("Admin usage reporting, quotas and audit retention passed.")


if __name__ == "__main__":
    main()

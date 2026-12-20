"""Logical storage limits, write atomicity and owner-wide quota races."""
import os
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from tempfile import TemporaryDirectory
from threading import Barrier
from types import SimpleNamespace as NS
from uuid import uuid4

from psycopg.errors import CheckViolation

from smoke import app, controller, db
from service import blobs


def main():
    client = app.test_client()
    headers = {"Origin": os.environ["PUBLIC_ORIGIN"]}
    endpoint = "/admin/storage-quotas"

    def post(path, user="alice", **data):
        return client.post(path, headers=headers, auth=(user, "pw"), data=data)

    def limit(scope, subject, value):
        return post(endpoint, "operator", scope=scope, subject=str(subject), mib=value).status_code

    assert client.get(endpoint, auth=("alice","pw")).status_code == 403
    assert post(endpoint, scope="owner", subject="alice", mib=0).status_code == 403
    first, second = [post("/storage", name=name).location for name in ("Alpha", "Beta")]
    a, b = first.split("/")[-1], second.split("/")[-1]
    assert limit("owner", "alice", "-1") == 400
    assert limit("owner", "alice", "1") == 303
    assert limit("workspace", a, "0") == 303
    assert post(first+"/files", file=(BytesIO(b"x"), "a")).status_code == 507
    assert not list(blobs.inventory(a))
    assert limit("workspace", a, "") == 303
    assert post(first+"/files", file=(BytesIO(b"x"*1048576), "a")).status_code == 302
    assert post(second+"/files", file=(BytesIO(b"x"), "b")).status_code == 507
    assert not list(blobs.inventory(b))
    assert limit("owner", "alice", "0") == 303
    page = client.get(endpoint, auth=("operator", "pw"))
    assert page.status_code == 200 and b"Over limit" in page.data
    with db() as c:
        c.execute("UPDATE workspace_file SET path='renamed' WHERE storage_id=%s", (a,))
        c.execute("DELETE FROM workspace_file WHERE storage_id=%s", (a,))
    assert limit("owner", "alice", "1") == 303
    barrier = Barrier(2)

    def concurrent_insert(sid):
        try:
            with db() as c:
                c.execute("INSERT INTO workspace_file VALUES (%s,'race',%s,NULL,750000)",(sid,uuid4()))
                barrier.wait(timeout=10)
            return True
        except CheckViolation as error:
            assert error.diag.constraint_name == "storage_limit"
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(concurrent_insert, (a,b))) == [False, True]

    with db() as c:
        assert not c.execute("SELECT 1 FROM pending_storage_growth").fetchall()
        sid = c.execute("SELECT storage_id FROM workspace_file WHERE path='race'").fetchone()["storage_id"]
        c.execute("INSERT INTO workspace_share VALUES (%s,'bob','editor')",(sid,))
        c.execute("INSERT INTO personal_storage(owner_id,name) VALUES ('bob','Bob')")
    assert limit("owner", "bob", "0") == 303
    assert post(f"/storage/{sid}/owner", member="bob", confirm_name="Alpha" if str(sid)==a else "Beta").status_code == 507
    with db() as c:
        chat = c.execute("INSERT INTO analysis_session(owner_id,storage_id) VALUES ('alice',%s) RETURNING id",(sid,)).fetchone()["id"]
        rid = c.execute("""INSERT INTO analysis_run(storage_id,session_id,request_key,prompt,status,pending_transcript)
            VALUES (%s,%s,%s,'test','running','complete') RETURNING id""",(sid,chat,uuid4())).fetchone()["id"]
        c.execute("INSERT INTO workspace_change VALUES (%s,'too-big',%s,700000)", (rid, uuid4()))
    job = NS(metadata=NS(uid=str(rid)),status=NS(conditions=[NS(type="Complete",status="True")]))
    controller.reconcile(None, NS(read_namespaced_job=lambda *args, **kwargs: job), rid)
    with db() as c:
        result = c.execute("SELECT status,failure_reason FROM analysis_run WHERE id=%s",(rid,)).fetchone()
        assert result["status"] == "failed" and "Storage limit exceeded" in result["failure_reason"], result
        assert not c.execute("SELECT 1 FROM workspace_file WHERE path='too-big'").fetchall()
    print("Workspace and owner limits, cleanup, concurrent writes, transfers and worker rejection passed.")


if __name__ == "__main__":
    with TemporaryDirectory() as root:
        os.environ["BLOB_ROOT"] = root
        main()

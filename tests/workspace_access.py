"""Exercise workspace grants and revocation against a dedicated migrated database."""
import base64
from datetime import datetime, timezone
from io import BytesIO
import os
import tempfile
from unittest.mock import patch
from uuid import uuid4
from kubernetes.client.exceptions import ApiException
from werkzeug.datastructures import MultiDict
from werkzeug.exceptions import BadRequest
from service import blobs
from service.connections import form_config
from smoke import app, controller, CompletedJobs, db, token


def delete_workspace(client, owner, member, admin):
    name="Delete shared workspace"
    loc=client.post("/storage",data={"name":name},headers=owner).location
    sid=loc.split("/")[-1]
    endpoint=f"/admin/storage/{sid}/delete"

    def delete(headers=admin, confirmation=name):
        return client.post(endpoint,headers=headers,data={"confirm_name":confirmation})

    assert delete(owner).status_code==403 and delete(member).status_code==403
    assert delete(confirmation=name+" ").status_code==400
    assert client.post(endpoint,headers=admin).status_code==400
    assert client.post(endpoint,headers={**admin,"Origin":"https://elsewhere"},data={"confirm_name":name}).status_code==403
    assert client.post(loc+"/sharing",headers=owner,data={"member":"bob","role":"editor"}).status_code==302
    assert client.post(loc+"/files",headers=owner,data={"file":(BytesIO(b"old"),"file.csv")}).status_code==302
    assert client.post(loc+"/files",headers=member,data={"file":(BytesIO(b"new"),"file.csv"),"directory":"empty"}).status_code==302
    assert client.get(loc+"/download?path=file.csv",headers=member).data==b"new"
    other=client.post("/storage",data={"name":"Keep workspace"},headers=owner).location
    assert client.post(other+"/files",headers=owner,data={"file":(BytesIO(b"keep"),"file.csv")}).status_code==302
    path=client.post("/sessions",headers=owner,data={"storage":sid}).location
    session=path.split("/")[-1]
    with db() as c:
        legacy=c.execute("INSERT INTO dataset(storage_id,name,csv_text) VALUES (%s,'legacy','x') RETURNING id",(sid,)).fetchone()["id"]
        c.execute("INSERT INTO workspace_file(storage_id,path,legacy_id,size_bytes) VALUES (%s,'legacy.csv',%s,1)",(sid,legacy))
        c.execute("UPDATE analysis_session SET dataset_id=%s WHERE id=%s",(legacy,session))
        rid=c.execute("""INSERT INTO analysis_run(storage_id,session_id,request_key,prompt,report)
            VALUES (%s,%s,%s,'report','{"title":"summary","columns":[],"rows":[]}') RETURNING id""",(sid,session,uuid4())).fetchone()["id"]
    assert delete().status_code==409
    with db() as c:
        c.execute("UPDATE analysis_run SET status='running' WHERE id=%s",(rid,))
    assert delete().status_code==409
    with db() as c:
        c.execute("UPDATE analysis_run SET status='succeeded' WHERE id=%s",(rid,))
        c.execute("INSERT INTO chat_event(run_id,kind,body) VALUES (%s,'output','test')",(rid,))
        c.execute("INSERT INTO run_preview(run_id,path,kind,body) VALUES (%s,'report.md','markdown',%s)",(rid,b'test'))
        c.execute("INSERT INTO job_cleanup VALUES (%s,'job-to-clean')",(rid,))
    published=client.post(f"/publish/{rid}",headers=owner,data={"readers":"bob"})
    assert published.status_code==302
    pid=published.location.split("/")[-1]
    # A competing submit or session expiration holds this lock before deletion.
    with db() as c:
        c.execute("SELECT id FROM analysis_session WHERE id=%s FOR UPDATE",(session,))
        assert delete().status_code==409

    original_remove=blobs.remove
    removed=[]

    def partial_failure(storage, blob):
        if removed:
            raise OSError("fixture object storage failure")
        original_remove(storage,blob)
        removed.append(blob)

    assert len(list(blobs.inventory(sid)))==2
    with patch.object(blobs,"remove",side_effect=partial_failure):
        assert delete().status_code==503
    assert len(list(blobs.inventory(sid)))==1
    assert name.encode() in client.get("/admin/storage",headers=admin).data
    for actor in (owner,member,admin):
        for url in (loc,loc+"/download?path=file.csv",path,published.location):
            assert client.get(url,headers=actor).status_code==404
    with db() as c:
        for table in ("workspace_file","workspace_folder","workspace_blob_name","workspace_share","analysis_session","analysis_run","dataset","publication"):
            assert not c.execute(f"SELECT 1 FROM {table} WHERE storage_id=%s",(sid,)).fetchone(),table
        for table in ("chat_event","run_preview"):
            assert not c.execute(f"SELECT 1 FROM {table} WHERE run_id=%s",(rid,)).fetchone(),table
        assert not c.execute("SELECT 1 FROM published_version WHERE publication_id=%s",(pid,)).fetchone()
        assert c.execute("SELECT 1 FROM job_cleanup WHERE run_id=%s",(rid,)).fetchone()
    assert delete(confirmation="wrong").status_code==400
    assert delete().location=="/admin/storage"
    assert delete().status_code==404
    assert not list(blobs.inventory(sid))
    assert name.encode() not in client.get("/admin/storage",headers=admin).data
    assert client.get(other+"/download?path=file.csv",headers=owner).data==b"keep"

    def pending_pvcs():
        with db() as c:
            return [str(row["storage_id"]) for row in c.execute("SELECT storage_id FROM workspace_pvc_cleanup")]

    class Cluster:
        requests=[]

        def delete_namespaced_persistent_volume_claim(self, name, namespace, **kwargs):
            self.requests.append((name,namespace))
            raise ApiException(status=503 if len(self.requests)==1 else 404)

    cluster=Cluster()
    assert pending_pvcs()==[sid]
    controller.cleanup_workspace_pvcs(cluster)
    assert pending_pvcs()==[sid]
    controller.cleanup_workspace_pvcs(cluster)
    assert not pending_pvcs()
    assert cluster.requests==[("data-"+sid,controller.ns)]*2


def delete_s3_personal_workspace(client, owner, admin):
    path=client.post("/sessions",headers=owner).location
    session=path.split("/")[-1]
    with db() as c:
        store=c.execute("""SELECT s.id,s.name FROM personal_storage s JOIN analysis_session a ON a.storage_id=s.id
            WHERE a.id=%s AND s.is_personal_default""",(session,)).fetchone()
    sid=store["id"]
    prefix=f"spaces/{sid}/"
    key=prefix+str(uuid4())
    objects=[dict(Key=key,Size=1,LastModified=datetime.now(timezone.utc))]
    with patch.dict(os.environ,{"S3_BUCKET":"fixture"}), patch.object(blobs,"s3") as factory:
        storage=factory.return_value
        storage.get_paginator.return_value.paginate.return_value=[{"Contents":objects}]
        response=client.post(f"/admin/storage/{sid}/delete",headers=admin,data={"confirm_name":store["name"]})
        assert response.status_code==302
        storage.get_paginator.assert_called_once_with("list_objects_v2")
        storage.get_paginator.return_value.paginate.assert_called_once_with(Bucket="fixture",Prefix=prefix)
        storage.delete_object.assert_called_once_with(Bucket="fixture",Key=key)
    assert client.get(path,headers=owner).status_code==404
    new_path=client.post("/sessions",headers=owner).location
    with db() as c:
        assert not c.execute("SELECT 1 FROM workspace_pvc_cleanup WHERE storage_id=%s",(sid,)).fetchone()
        new=c.execute("SELECT storage_id FROM analysis_session WHERE id=%s",(new_path.split("/")[-1],)).fetchone()
        assert new["storage_id"]!=sid


def main():
    os.environ.setdefault("MODEL_URL","http://localhost/unused")
    original=MultiDict({"url":"https://old.example","model_id":"m","token":"fixture"})
    saved=form_config(original,"models",True,{})
    original.pop("token")
    assert form_config(original,"models",True,saved)["token"]==saved["token"]
    original["url"]="https://new.example"
    try:
        form_config(original,"models",True,saved)
    except BadRequest:
        pass
    else:
        raise AssertionError("saved credential reused at another endpoint")
    client=app.test_client()
    def headers(name):
        return {"Origin":"https://test","Authorization":"Basic "+base64.b64encode((name+":pw").encode()).decode()}
    owner,member,admin=map(headers,("alice","bob","operator"))
    with tempfile.TemporaryDirectory() as root:
        os.environ["BLOB_ROOT"]=root
        loc=client.post("/storage",data={"name":"Shared CSV"},headers=owner).location
        sid=loc.split("/")[-1]
        assert client.post("/storage",data={"name":"bad\x00name"},headers=owner).status_code==400
        assert client.get("/admin/storage",headers=member).status_code==403
        assert client.get("/admin/storage?q=bad%00query",headers=admin).status_code==400
        assert client.post(f"/admin/storage/{sid}/rename",headers=member,data={"name":"Denied"}).status_code==403
        assert client.post(f"/admin/storage/{sid}/rename",headers=admin,data={"name":"bad\x00name"}).status_code==400
        assert client.post(f"/admin/storage/{sid}/rename",headers=admin,data={"name":"Shared CSV"}).status_code==302
        assert client.post(loc+"/rename",headers=member,data={"name":"Denied"}).status_code==404
        assert client.post(loc+"/rename",headers=admin,data={"name":"Denied"}).status_code==404
        assert client.post(loc+"/rename",headers=owner,data={"name":"Renamed CSV"}).status_code==302
        assert b"Renamed CSV" in client.get(loc,headers=owner).data
        assert client.post(loc+"/rename",headers=owner,data={"name":"Shared CSV"}).status_code==302
        assert client.post(loc+"/sharing",headers=admin,data={"member":"bob","role":"viewer"}).status_code==404
        assert client.post(loc+"/sharing",headers=owner,data={"member":"bad\x00user","role":"remove"}).status_code==400
        def grant(role):
            return client.post(loc+"/sharing",headers=owner,data={"member":"bob","role":role})
        def message(path):
            return client.post(path,headers=member,data={"key":str(uuid4()),"prompt":"분석"})
        assert client.post(loc+"/files",headers=owner,data={"file":(BytesIO(b"x"),"test.csv")}).status_code==302
        assert client.get(loc,headers=member).status_code==404
        assert grant("viewer").status_code==302
        assert client.post(loc+"/rename",headers=member,data={"name":"Denied"}).status_code==404
        assert b"Shared CSV" in client.get("/?view=files",headers=member).data
        assert client.get(loc+"/download?path=test.csv",headers=member).data==b"x"
        assert client.post(loc+"/manage",headers=member,data={"action":"delete","source":"test.csv"}).status_code==404
        assert client.post("/sessions",headers=member,data={"storage":sid}).status_code==404
        assert client.get(loc+"/cleanup",headers=member).status_code==404
        assert client.post(loc+"/sharing",headers=member,data={"member":"bob","role":"editor"}).status_code==404
        assert grant("editor").status_code==302
        assert client.post(loc+"/rename",headers=member,data={"name":"Denied"}).status_code==404
        assert client.post(loc+"/manage",headers=member,data={"action":"mkdir","name":"분석"}).status_code==302
        path=client.post("/sessions",headers=member,data={"storage":sid}).location
        assert client.get(path,headers=member).status_code==200
        assert client.get(path,headers=owner).status_code==404
        assert client.get(path,headers=admin).status_code==404
        with db() as c:
            result=c.execute("""INSERT INTO analysis_run(storage_id,session_id,request_key,prompt,status,report)
                             VALUES(%s,%s,%s,'summary','succeeded','{"title":"summary"}') RETURNING id""",
                             (sid,path.split("/")[-1],uuid4())).fetchone()["id"]
        assert client.post(f"/publish/{result}",headers=member,data={"readers":"alice"}).status_code==404
        assert message(path).status_code==302 and message(path).status_code==302
        with db() as c:
            rid=c.execute("SELECT id FROM claim_analysis()").fetchone()["id"]
            c.execute("UPDATE analysis_run SET pending_transcript='staged' WHERE id=%s",(rid,))
        auth={"Authorization":"Bearer "+token(rid)}
        assert client.get(f"/internal/{rid}/input",headers=auth).status_code==200
        assert grant("viewer").status_code==302
        assert client.get(path,headers=member).status_code==404 and message(path).status_code==404
        assert client.get(f"/internal/{rid}/input",headers=auth).status_code==404
        assert client.get(loc,headers=member).status_code==200
        assert grant("editor").status_code==302
        assert client.get(f"/internal/{rid}/input",headers=auth).status_code==404
        controller.tick(None,CompletedJobs())
        with db() as c:
            statuses={r["status"] for r in c.execute("SELECT status FROM analysis_run WHERE storage_id=%s",(sid,))}
            assert statuses=={"canceled","failed","succeeded"}
            assert c.execute("SELECT transcript FROM analysis_session WHERE id=%s",(path.split("/")[-1],)).fetchone()["transcript"] is None
        assert grant("remove").status_code==302
        assert client.get(loc+"/download?path=test.csv",headers=member).status_code==404
        assert b"Shared CSV" not in client.get("/?view=files",headers=member).data
        delete_workspace(client,owner,member,admin)
        delete_s3_personal_workspace(client,owner,admin)
    print("Workspace roles, session revocation, admin deletion and cleanup retry passed.")


if __name__=="__main__":
    main()

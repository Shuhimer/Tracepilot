"""Exercise workspace grants and revocation against a dedicated migrated database."""
import base64
import json
from contextlib import contextmanager
from datetime import datetime, timezone
from io import BytesIO
import os
import tempfile
from unittest.mock import patch
from uuid import uuid4
from flask import template_rendered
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
    checked=client.post(loc+"/files/check",headers=member,json={"paths":["file.csv"]})
    assert checked.status_code==200
    assert client.post(loc+"/files",headers=member,data={"file":(BytesIO(b"new"),"file.csv"),"directory":"empty","replacements":json.dumps(checked.json["conflicts"])}).status_code==302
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


@contextmanager
def rendered_context():
    contexts=[]

    def record(sender, template, context, **kwargs):
        contexts.append(context)

    with template_rendered.connected_to(record,app):
        yield contexts


def owner_delete_workspace(client,owner,member,admin):
    name="Owner removes workspace"
    loc=client.post("/storage",data={"name":name},headers=owner).location
    endpoint=loc+"/delete"
    confirmation={"confirm_name":name}
    assert client.post(loc+"/sharing",headers=owner,data={"member":"bob","role":"editor"}).status_code==302
    for actor in (member,admin):
        assert client.post(endpoint,headers=actor,data=confirmation).status_code==404
    assert client.post(endpoint,headers=owner,data={"confirm_name":name+" "}).status_code==400
    assert client.post(endpoint,headers={**owner,"Origin":"https://elsewhere"},data=confirmation).status_code==403
    with patch.object(blobs,"remove_workspace",side_effect=OSError("fixture object storage failure")):
        assert client.post(endpoint,headers=owner,data=confirmation).status_code==503
    for actor in (owner,member,admin):
        assert client.get(loc,headers=actor).status_code==404
        with rendered_context() as pages:
            assert client.get("/?view=files",headers=actor).status_code==200
        assert [row["name"] for row in pages[0]["pending_cleanup"]]==([name] if actor is owner else [])
    assert client.post(endpoint,headers=member,data=confirmation).status_code==404
    assert client.post(endpoint,headers=owner,data=confirmation).location=="/?view=files"
    assert client.post(endpoint,headers=owner,data=confirmation).status_code==404


def inactive_workspace_cleanup(client,owner,member,admin):
    def create(name):
        return client.post("/storage",data={"name":name},headers=owner).location.split("/")[-1]

    def old(*ids):
        with db() as c:
            c.execute("UPDATE workspace_activity SET last_active_at=now()-interval '120 days' WHERE storage_id=ANY(%s::uuid[])",(list(ids),))

    def activity(sid):
        with db() as c:
            return c.execute("SELECT last_active_at FROM workspace_activity WHERE storage_id=%s",(sid,)).fetchone()["last_active_at"]

    unused=create("Inactive cleanup")
    reopened=create("Inactive cleanup")
    fresh=create("Inactive cleanup")
    busy=create("Inactive cleanup busy")
    locked=create("Inactive cleanup locked")
    failed=create("Inactive cleanup failure")
    changed=create("Inactive cleanup changed")
    path=f"/storage/{reopened}"
    assert client.post(path+"/files",headers=owner,data={"file":(BytesIO(b"x"),"example.csv")}).status_code==302
    assert client.post(path+"/sharing",headers=owner,data={"member":"bob","role":"viewer"}).status_code==302
    chat=client.post("/sessions",headers=owner,data={"storage":reopened}).location
    busy_chat=client.post("/sessions",headers=owner,data={"storage":busy}).location
    assert client.post(busy_chat,headers=owner,data={"key":str(uuid4()),"prompt":"queued"}).status_code==302
    old(unused,reopened,busy,locked,failed,changed)
    before=activity(reopened)
    for url,actor in (("/?view=files",member),("/?view=chats",owner),("/admin/storage",admin),
                      (path,admin),(chat+"?fragment=1",owner)):
        assert client.get(url,headers=actor).status_code==200
        assert activity(reopened)==before
    assert client.get(path+"/download?path=missing.csv",headers=member).status_code==404
    assert activity(reopened)==before
    for url,actor in ((path,member),(path+"/download?path=example.csv",member),(chat,owner),
                      (f"/?space={reopened}",owner)):
        old(reopened)
        before=activity(reopened)
        assert client.get(url,headers=actor).status_code==200
        assert activity(reopened)>before
    old(reopened)

    assert client.get("/admin/storage?inactive_days=0",headers=admin).status_code==400
    with rendered_context() as pages:
        assert client.get("/admin/storage?q=inactive+cleanup&inactive_days=90",headers=admin).status_code==200
    candidates={str(row["id"]):row["cleanup_selection"] for row in pages[0]["stores"]}
    assert set(candidates)=={unused,reopened,busy,locked,failed,changed}

    endpoint="/admin/storage/inactive/delete"

    def delete(selected,actor=admin,days="90",confirmation="delete"):
        data=MultiDict([("inactive_days",days),("confirm",confirmation),("q","inactive cleanup")])
        for value in selected:
            data.add("selected",value)
        return client.post(endpoint,headers=actor,data=data)

    selected=list(candidates.values())
    assert delete(selected,member).status_code==403
    assert delete(selected,days="89").status_code==400
    assert delete(selected,confirmation="").status_code==400
    assert delete([candidates[unused],"tampered"]).status_code==400
    assert delete([candidates[unused]]*2).status_code==400
    assert delete([candidates[unused]]*101).status_code==400
    assert activity(unused)
    assert client.get(path,headers=member).status_code==200
    # The snapshot also protects a change where the current activity is still old.
    with db() as c:
        c.execute("UPDATE workspace_activity SET last_active_at=last_active_at+interval '1 second' WHERE storage_id=%s",(changed,))
    remove_workspace=blobs.remove_workspace

    def fail_one(sid):
        if str(sid)==failed:
            raise OSError("fixture object storage failure")
        remove_workspace(sid)

    with db() as c:
        c.execute("SELECT storage_id FROM workspace_activity WHERE storage_id=%s FOR UPDATE",(locked,))
        with patch.object(blobs,"remove_workspace",side_effect=fail_one),rendered_context() as pages:
            assert delete(selected).status_code==200
    result=pages[0]["cleanup_result"]
    assert (result["removed"],result["skipped"],result["failed"])==(1,4,1)
    assert {str(item["id"]):item["status"] for item in result["items"]}=={
        unused:"deleted",reopened:"changed",changed:"changed",busy:"busy",locked:"busy",failed:"failed"}
    assert client.get(f"/storage/{unused}",headers=owner).status_code==404
    assert client.get(f"/storage/{fresh}",headers=owner).status_code==200
    assert client.get(path+"/download?path=example.csv",headers=member).data==b"x"
    assert client.post(f"/admin/storage/{failed}/delete",headers=admin,
                       data={"confirm_name":"Inactive cleanup failure"}).status_code==302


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
        # Administrators can view and download any workspace, but cannot change its files.
        admin_view=client.get(loc,headers=admin)
        assert admin_view.status_code==200 and b"test.csv" in admin_view.data and b'class="file-upload"' not in admin_view.data
        assert client.get(loc+"/download?path=test.csv",headers=admin).data==b"x"
        assert client.post(loc+"/files",headers=admin,data={"file":(BytesIO(b"y"),"admin.csv")}).status_code==404
        assert client.post(loc+"/files",headers=admin,data={"file":(BytesIO(b"y"),"test.csv")}).status_code==404
        for action,extra in (("mkdir",{"name":"관리자"}),("rename",{"source":"test.csv","name":"renamed.csv"}),
                             ("move",{"source":"test.csv","folder":"x"}),("copy",{"source":"test.csv","folder":"x"})):
            assert client.post(loc+"/manage",headers=admin,data={"action":action,**extra}).status_code==404,action
        assert client.get(loc+"/download?path=test.csv",headers=owner).data==b"x"
        with db() as c:
            assert [r["path"] for r in c.execute("SELECT path FROM workspace_file WHERE storage_id=%s",(sid,))]==["test.csv"]
            assert not c.execute("SELECT 1 FROM workspace_folder WHERE storage_id=%s",(sid,)).fetchone()
        # Deleting is the one file change an administrator may make. The browser offers only Open and Delete.
        assert b'id="delete"' in admin_view.data and b'id="open"' in admin_view.data
        for hidden in (b'id="rename"',b'id="mkdir"',b'id="copy"',b'id="cut"',b'id="paste"',b'data-action="rename"',b'data-action="copy"'):
            assert hidden not in admin_view.data,hidden
        assert client.post(loc+"/files",headers=owner,data={"file":(BytesIO(b"z"),"scratch.csv")}).status_code==302
        assert client.post(loc+"/manage",headers=admin,data={"action":"delete","source":"scratch.csv"}).status_code==302
        with db() as c:
            assert [r["path"] for r in c.execute("SELECT path FROM workspace_file WHERE storage_id=%s",(sid,))]==["test.csv"]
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
        # Members publish their own results; readers see them while the publisher keeps analysis access.
        report=client.post(f"/publish/{result}",headers=member,data={"readers":"alice"})
        assert report.status_code==302,report.status_code
        report=report.location
        assert client.get(report,headers=owner).status_code==200 and client.get(report,headers=admin).status_code==404
        with db() as c:
            assert c.execute("SELECT actor FROM workspace_audit WHERE storage_id=%s AND action='report_published'",(sid,)).fetchone()["actor"]=="bob"
        assert message(path).status_code==302 and message(path).status_code==302
        with db() as c:
            rid=c.execute("SELECT id FROM claim_analysis()").fetchone()["id"]
            c.execute("UPDATE analysis_run SET pending_transcript='staged' WHERE id=%s",(rid,))
        auth={"Authorization":"Bearer "+token(rid)}
        assert client.get(f"/internal/{rid}/input",headers=auth).status_code==200
        assert grant("viewer").status_code==302
        assert client.get(path,headers=member).status_code==404 and message(path).status_code==404
        assert client.get(report,headers=owner).status_code==404 and client.get(report,headers=member).status_code==404
        assert report.rsplit("/",1)[-1].encode() not in client.get("/?view=reports",headers=owner).data
        assert client.get(f"/internal/{rid}/input",headers=auth).status_code==404
        assert client.get(loc,headers=member).status_code==200
        assert grant("editor").status_code==302
        assert client.get(report,headers=owner).status_code==200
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
        owner_delete_workspace(client,owner,member,admin)
        inactive_workspace_cleanup(client,owner,member,admin)
    print("Workspace roles, session revocation, owner deletion, inactive cleanup and cleanup retry passed.")


if __name__=="__main__":
    main()

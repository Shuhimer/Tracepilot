"""Exercise workspace grants and revocation against a dedicated migrated database."""
import base64
from io import BytesIO
import os
import tempfile
from uuid import uuid4
from werkzeug.datastructures import MultiDict
from werkzeug.exceptions import BadRequest
from service.connections import form_config
from smoke import app, controller, CompletedJobs, db, token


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
    print("Workspace roles, private sessions, queued and running revocation passed.")


if __name__=="__main__":
    main()

"""Run against a dedicated empty migrated PostgreSQL database; uses a mock model."""
import base64
import json
import os
import tempfile
import threading
import uuid
from io import BytesIO

from flask import Flask, Response, request
from werkzeug.security import generate_password_hash
from werkzeug.serving import make_server

os.environ.update(USERS_JSON=json.dumps({u:generate_password_hash("pw") for u in ["alice","bob","operator"]}),
                  ADMIN_USERS_JSON='["operator"]', WORKER_SECRET=uuid.uuid4().hex, PUBLIC_ORIGIN="https://test", MODEL_ID="test-model",MODEL_KEY="test")
from service.app import app, db, token
from service import controller

provider = Flask("fixture")
observed = []

@provider.post("/model")
def model():
    observed.append(request.json["messages"])
    def event(delta, finish=None):
        payload = {"id":"r","model":"test-model","object":"chat.completion.chunk","choices":[{"index":0,"delta":delta,"finish_reason":finish}]}
        return "data: "+json.dumps(payload)+"\n\n"
    if observed[-1][-1]["role"]=="user" and "FIRST_REQUEST" in json.dumps(observed[-1][-1]):
        mention='@"월별 자료/매출 집계.csv"'
        content=observed[-1][-1]["content"]
        assert mention in (content if isinstance(content,str) else "".join(part.get("text","") for part in content))
        command = """python -c 'import csv,json,os; json.dump(dict(question="Period?",options=["Month","Year"],images=["icon.gif"]),open(os.environ["WORKSPACE_RESPONSE"],"w")); open("summary.md","w").write("# Summary"); rows=list(csv.reader(open("월별 자료/매출 집계.csv"))); json.dump(dict(title="Sales",sources=["월별 자료/매출 집계.csv"],method="월별 합계",columns=rows[0],rows=rows[1:]),open("report.json","w"))'"""
        call = {"index":0,"id":"call_data","type":"function","function":{"name":"bash","arguments":json.dumps({"command":command})}}
        return Response(event({"role":"assistant","tool_calls":[call]})+event({},"tool_calls")+"data: [DONE]\n\n",mimetype="text/event-stream")
    return Response(event({"role":"assistant","content":"fixture answer"})+event({},"stop")+"data: [DONE]\n\n",mimetype="text/event-stream")


def serve(app):
    srv = make_server("127.0.0.1",0,app,threaded=True)
    threading.Thread(target=srv.serve_forever,daemon=True).start()
    return "http://127.0.0.1:"+str(srv.server_port)


class CompletedJobs:
    def read_namespaced_job(self,*args,**kwargs):
        from types import SimpleNamespace as NS
        return NS(metadata=NS(uid="smoke",resource_version="1"),status=NS(conditions=[NS(status="True",type="Complete")]))
    def patch_namespaced_job(self,*args,**kwargs): pass


def main():
    if not os.getenv("S3_BUCKET") and not os.getenv("BLOB_ROOT"):
        os.environ["BLOB_ROOT"]=tempfile.mkdtemp()
    os.environ["MODEL_URL"]=serve(provider)+"/model"
    host=serve(app)
    client=app.test_client()
    def headers(user):
        return {"Origin":"https://test","Authorization":"Basic "+base64.b64encode((user+":pw").encode()).decode()}
    alice,bob=headers("alice"),headers("bob")
    assert client.post("/storage",data={"name":"sales"},headers=alice).status_code==302
    with db() as c:
        store=c.execute("SELECT id FROM personal_storage WHERE owner_id='alice' ORDER BY ctid DESC LIMIT 1").fetchone()["id"]
    assert client.post(f"/storage/{store}/files",data={"file":(BytesIO(b"month,sales\nJan,10\n"),"sales.csv")},headers=alice).status_code==302
    assert client.get(f"/storage/{store}",headers=bob).status_code==404
    assert b"sales.csv" in client.get(f"/storage/{store}",headers=alice).data
    operator=headers("operator")
    page="/settings/connections/"
    config={"kind":"models","label":"Personal analysis","model_id":"analysis","url":"https://model.example/chat","token":"test-only"}
    assert client.post(page+"shared",headers=alice,data=config).status_code==403
    assert client.post(page+"personal",headers=alice,data=config).status_code==400
    from unittest.mock import patch
    with patch("service.connections.test_http",return_value=(True,"ok")):
        proof=client.post(page+"personal/test",headers=alice,data=config).get_json()["id"]
    assert client.post(page+"personal",headers=alice,data={**config,"model_id":"different","proof":proof}).status_code==400
    assert client.post(page+"personal",headers=alice,data={**config,"proof":proof}).status_code==302
    assert client.post(page+"personal",headers=alice,data={**config,"proof":proof}).status_code==400
    with db() as c:
        entry=c.execute("SELECT id,config FROM runtime_connection WHERE owner_id='alice' AND label='Personal analysis'").fetchone()
    assert entry["config"]["token"]!="test-only"
    assert b"test-only" not in client.get(page+"personal",headers=alice).data
    assert entry["id"].encode() not in client.get("/",headers=bob).data
    assert client.post(page+"personal",headers=bob,data={"id":entry["id"],"action":"delete"}).status_code==404
    assert client.post(page+"personal",headers=alice,data={"id":entry["id"],"action":"delete"}).status_code==302
    directory="/admin/storage"
    assert client.get(directory,headers=bob).status_code==403
    assert client.post("/storage",data={"name":"engineering"},headers=bob).status_code==302
    listing=client.get(directory,headers=operator).data
    assert b"sales" in listing and b"engineering" in listing
    assert b"engineering" not in client.get(directory+"?q=alice",headers=operator).data
    assert client.post(f"{directory}/{store}/rename",data={"name":"renamed"},headers=bob).status_code==403
    assert client.post(f"{directory}/{store}/rename",data={"name":"renamed"},headers=operator).status_code==302
    assert b"renamed" in client.get("/",headers=alice).data
    assert b"sales.csv" in client.get(f"/storage/{store}",headers=operator).data
    assert client.post(f"/storage/{store}/files",headers=operator,data={"file":(BytesIO(b"demo"),"new.txt")}).status_code==302
    assert client.get(f"/storage/{store}/download?path=new.txt",headers=operator).data==b"demo"
    assert client.post(f"/storage/{store}/manage",headers=bob,data={"action":"delete","source":"new.txt"}).status_code==404
    assert client.post(f"/storage/{store}/manage",headers=operator,data={"action":"delete","source":"new.txt"}).status_code==302
    assert client.post("/sessions",data={"storage":str(store)},headers=operator).status_code==404
    added=client.post("/storage/personal/files",headers={**alice,"Accept":"application/json"},
                      data={"file":(BytesIO(b"monthly"),"archive/month.csv"),"directory":"empty"}).get_json()
    personal="/storage/"+added["storage"]
    assert client.get(personal+"/search?q=month",headers=alice).get_json()==["archive/month.csv"]
    assert client.get(personal+"/search?q=month",headers=bob).status_code==404
    assert b"archive/month.csv" in client.get(personal+"?find=month",headers=alice).data
    # A one-pixel GIF also checks that history retains the version preceding a rename.
    gif=base64.b64decode("R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw==")
    assert client.post(f"/storage/{store}/files",data={"file":(BytesIO(gif),"icon.gif")},headers=alice).status_code==302
    def manage(action,**fields):
        return client.post(f"/storage/{store}/manage",data={"action":action,**fields},headers=alice)
    assert manage("mkdir",name="archive").status_code==302
    assert manage("copy",source="sales.csv",folder="archive").status_code==302
    assert manage("copy",source="sales.csv",folder="archive").status_code==409
    assert manage("rename",source="sales.csv",folder="archive",name="old.csv").status_code==302
    assert manage("move",source="archive/old.csv").status_code==302
    assert manage("delete",source="old.csv").status_code==302
    path=client.post("/sessions",data={"storage":str(store)},headers=alice).location
    assert client.get(path,headers=bob).status_code==404
    assert client.post(path+"/settings",headers=bob,data={"model":""}).status_code==404
    assert client.post(path+"/settings",headers=alice,data={"model":"unregistered"}).status_code==400
    with tempfile.TemporaryDirectory() as workspace:
        os.environ["WORKSPACE_ROOT"]=workspace
        for prompt in ["FIRST_REQUEST","FOLLOWUP_REQUEST"]:
            if prompt=="FIRST_REQUEST":
                assert client.post(f"/storage/{store}/files",headers=alice,data={"file":(BytesIO(b"month,sales\nJan,10\n"),"월별 자료/매출 집계.csv")}).status_code==302
                assert client.post(path,data={"key":str(uuid.uuid4()),"prompt":'@"월별 자료/매출 집계.csv" '+prompt},headers=alice).status_code==302
            else:
                anchor=("question-"+str(report_id)).encode()
                assert anchor in client.get("/",headers=alice).data
                assert anchor not in client.get("/",headers=bob).data
                assert anchor in client.get(path,headers=alice).data
                image=f"/runs/{report_id}/images/0"
                assert manage("rename",source="icon.gif",name="renamed.gif").status_code==302
                assert client.get(image,headers=alice).data==gif
                assert client.get(image,headers=bob).status_code==404
                reply=f"{path}/answer/{report_id}"
                data={"choice":"Month","note":prompt}
                assert client.post(reply,data=data,headers=bob).status_code==404
                assert client.post(reply,data={"choice":"Other"},headers=alice).status_code==400
                for _ in range(2):
                    assert client.post(reply,data=data,headers=alice).status_code==302
                assert anchor not in client.get("/",headers=alice).data
            with db() as c:
                rid=c.execute("SELECT id FROM claim_analysis()").fetchone()["id"]
            if prompt=="FIRST_REQUEST": report_id=rid
            os.environ.update(RUN_URL=host+"/internal/"+str(rid),RUN_TOKEN=token(rid))
            import subprocess,sys
            subprocess.run([sys.executable,"-m","service.worker"],check=True)
            if prompt=="FIRST_REQUEST":
                preview=f"/runs/{rid}/preview?path=summary.md"
                assert b"<h1>Summary</h1>" in client.get(preview,headers=alice).data
                assert client.get(preview,headers=bob).status_code==404
            controller.tick(None,CompletedJobs())
            if prompt=="FIRST_REQUEST":
                assert b"<h1>Summary</h1>" in client.get(preview,headers=alice).data
            assert b"fixture answer" in client.get(path,headers=alice).data
        assert client.get(f"/storage/{store}/download?path=report.json",headers=alice).status_code==200
        assert b'class="command"' in client.get(path,headers=alice).data
        assert "FIRST_REQUEST" in json.dumps(observed[-1])
        assert "FOLLOWUP_REQUEST" in json.dumps(observed[-1][-1])
        with db() as c:
            assert c.execute("SELECT count(*) n FROM analysis_run WHERE session_id=%s",(path.split("/")[-1],)).fetchone()["n"]==2
    review=f"/runs/{report_id}/preview?path=report.json"
    import hashlib
    digest=hashlib.sha256(b"month,sales\nJan,10\n").hexdigest().encode()
    first=client.get(review,headers=alice).data
    assert digest in first and "첫 게시".encode() in first
    assert client.get(review,headers=bob).status_code==404
    pub=client.post("/publish/"+str(report_id),headers=alice).location
    assert b"Sales" in client.get(pub,headers=alice).data
    assert "현재 게시본과 동일".encode() in client.get(review,headers=alice).data
    assert client.get(pub,headers=bob).status_code==404
    shared=client.post("/publish/"+str(report_id),data={"readers":"bob"},headers=alice).location
    assert shared==pub and client.get(pub,headers=bob).status_code==200
    assert client.post(pub+"/remove",headers=bob).status_code==404
    with db() as c:
        c.execute("UPDATE analysis_session SET expires_at=now() WHERE id=%s",(path.split("/")[-1],))
    controller.tick(None,CompletedJobs())
    assert client.get(path,headers=alice).status_code==404
    assert digest in client.get(pub,headers=alice).data
    print("Two-turn worker, owner isolation, publication and expiry passed.")


if __name__=="__main__": main()

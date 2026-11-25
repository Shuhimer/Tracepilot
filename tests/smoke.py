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

os.environ.update(USERS_JSON=json.dumps({u:generate_password_hash("pw") for u in ["alice","bob"]}),
                  WORKER_SECRET=uuid.uuid4().hex, PUBLIC_ORIGIN="https://test", MODEL_ID="test-model",MODEL_KEY="test")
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
        command = """python -c 'import csv,json; rows=list(csv.reader(open("sales.csv"))); json.dump(dict(title="Sales",columns=rows[0],rows=rows[1:]),open("report.json","w"))'"""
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
    path=client.post("/sessions",data={"storage":str(store)},headers=alice).location
    assert client.get(path,headers=bob).status_code==404
    with tempfile.TemporaryDirectory() as workspace:
        os.environ["WORKSPACE_ROOT"]=workspace
        for prompt in ["FIRST_REQUEST","FOLLOWUP_REQUEST"]:
            assert client.post(path,data={"key":str(uuid.uuid4()),"prompt":prompt},headers=alice).status_code==302
            with db() as c:
                rid=c.execute("SELECT id FROM claim_analysis()").fetchone()["id"]
            if prompt=="FIRST_REQUEST": report_id=rid
            os.environ.update(RUN_URL=host+"/internal/"+str(rid),RUN_TOKEN=token(rid))
            import subprocess,sys
            subprocess.run([sys.executable,"-m","service.worker"],check=True)
            controller.tick(None,CompletedJobs())
            assert b"fixture answer" in client.get(path,headers=alice).data
        assert client.get(f"/storage/{store}/download?path=report.json",headers=alice).status_code==200
        assert b'class="command"' in client.get(path,headers=alice).data
        assert "FIRST_REQUEST" in json.dumps(observed[-1])
    pub=client.post("/publish/"+str(report_id),headers=alice).location
    assert b"Sales" in client.get(pub,headers=alice).data
    assert client.get(pub,headers=bob).status_code==404
    shared=client.post("/publish/"+str(report_id),data={"readers":"bob"},headers=alice).location
    assert shared==pub and client.get(pub,headers=bob).status_code==200
    assert client.post(pub+"/remove",headers=bob).status_code==404
    with db() as c:
        c.execute("UPDATE analysis_session SET expires_at=now() WHERE id=%s",(path.split("/")[-1],))
    controller.tick(None,CompletedJobs())
    assert client.get(path,headers=alice).status_code==404
    assert client.get(pub,headers=alice).status_code==200
    print("Two-turn worker, owner isolation, publication and expiry passed.")


if __name__=="__main__": main()

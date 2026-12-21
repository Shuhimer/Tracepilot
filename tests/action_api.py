"""Exercise explicit write permissions, replay and personal callback consent offline."""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import os
import re
from unittest.mock import patch
from uuid import uuid4

from smoke import app, db
from service import integration_api as hooks


def main():
    client = app.test_client()
    origin = {"Origin":os.environ["PUBLIC_ORIGIN"]}
    os.environ.update(TRACEPILOT_INTEGRATION_API="true", TRACEPILOT_PERSONAL_TOKENS="true",
                      TRACEPILOT_WEBHOOK_URL="https://example.test/events",TRACEPILOT_WEBHOOK_SECRET="s"*32)
    os.environ.pop("TRACEPILOT_API_WRITES",None)
    with db() as c:
        space=c.execute("INSERT INTO personal_storage(owner_id) VALUES ('bob') RETURNING id").fetchone()["id"]
        private=c.execute("INSERT INTO personal_storage(owner_id) VALUES ('alice') RETURNING id").fetchone()["id"]
        c.execute("INSERT INTO workspace_share VALUES (%s,'alice','editor')",(space,))
        def session(storage,owner):
            return c.execute("INSERT INTO analysis_session(storage_id,owner_id) VALUES (%s,%s) RETURNING id",
                             (storage,owner)).fetchone()["id"]
        sid,other,outside=session(space,"alice"),session(space,"bob"),session(private,"alice")
        c.execute("""INSERT INTO chat_schedule(session_id,storage_id,owner_id,prompt,local_time,zone,next_at,linked_session)
                    VALUES (%s,%s,'alice','weekly','12:00','UTC',now(),%s)""",(sid,space,sid))
        c.execute("INSERT INTO usage_policy(scope,subject,monthly_runs) VALUES ('user','alice',0)")

    def ui(path, **data):
        return client.post(path,auth=("alice","pw"),headers=origin,data=data)

    def issue(**flags):
        page=ui("/settings/tokens",workspace=space,days=30,label="Integration",**flags)
        assert page.status_code==200
        return {"Authorization":"Bearer "+re.search(r"tp_[A-Za-z0-9_-]{43}",page.text).group()}

    url="/api/v1"
    submit=f"{url}/sessions/{sid}/runs"
    workflow=f"{url}/workflows/{sid}/runs"
    request={"request_key":str(uuid4()),"prompt":"confidential"}
    read=issue()
    assert ui("/settings/tokens",workspace=space,days=30,label="Denied",run="on").status_code==403
    assert client.post(submit,headers=read,json=request).status_code==404
    os.environ["TRACEPILOT_API_WRITES"]="true"
    assert ui(submit).status_code==403
    assert client.post(submit,headers=read,json=request).status_code==403
    writer=issue(run="on")
    uploader=issue(upload="on")
    trigger=issue(workflow="on")
    assert client.post(submit,headers=uploader,json=request).status_code==403
    assert client.post(workflow,headers=writer,json=request).status_code==403
    for invalid in [other,outside]:
        assert client.post(f"{url}/sessions/{invalid}/runs",headers=writer,json=request).status_code==404
    assert client.post(submit,headers=writer,json={"request_key":"bad","prompt":"x"}).status_code==400
    with ThreadPoolExecutor(2) as pool:
        responses=list(pool.map(lambda _:app.test_client().post(submit,headers=writer,json=request),range(2)))
    assert sorted(r.status_code for r in responses)==[200,202],responses
    assert len({r.json["id"] for r in responses})==1
    rid=responses[0].json["id"]
    run=f"{url}/runs/{rid}"
    assert responses[0].json["wait_reason"]=="user_monthly"
    assert client.get(run,headers=read).json["wait_reason"]=="user_monthly"
    assert client.post(submit,headers=writer,json=dict(request,prompt="changed")).status_code==409
    assert client.post(run+"/cancel",headers=read).status_code==403
    live=client.get(run+"/events",headers=read,buffered=False)
    assert b"queued" in next(iter(live.response))
    live.close()
    config=hooks.configuration()
    hooks.configure(config[2],personal=True)
    assert client.post(run+"/cancel",headers=writer).json["status"]=="canceled"
    assert client.post(run+"/cancel",headers=writer).json["status"]=="canceled"
    events=client.get(run+"/events",headers=read)
    assert events.mimetype=="text/event-stream" and b"canceled" in events.data and b"confidential" not in events.data
    assert not hooks.deliver_one(config)
    assert ui("/notifications/webhooks",target="old",status="failed").status_code==409
    assert ui("/notifications/webhooks",target=config[2],status="canceled").status_code==303
    assert b"Personal webhooks" in client.get("/notifications",auth=("alice","pw")).data
    body={"request_key":str(uuid4())}
    first=client.post(workflow,headers=trigger,json=body)
    assert first.status_code==202,first.data
    assert client.post(workflow,headers=trigger,json=body).json["id"]==first.json["id"]
    wurl=f"{url}/runs/{first.json['id']}/cancel"
    assert client.post(wurl,headers=writer).status_code==200
    with patch.object(hooks.account_status,"configured",return_value=True), \
         patch.object(hooks.account_status,"status",return_value="UNKNOWN"),patch.object(hooks,"post") as send:
        assert hooks.deliver_one(config) and not send.called
        with db() as c:
            outbox=c.execute("UPDATE webhook_outbox SET available_at=now() RETURNING attempts").fetchall()
            assert outbox==[{"attempts":0}]
    with patch.object(hooks,"post",return_value=True) as send:
        assert hooks.deliver_one(config)
        assert send.call_count==1 and send.call_args.args[2]["run_id"]==first.json["id"]
    replay=client.post(workflow,headers=trigger,json=body)
    assert replay.status_code==200 and replay.json["id"]==first.json["id"]
    before=client.post(submit,headers=writer,json=dict(request,request_key=str(uuid4())))
    assert client.post(f"{url}/runs/{before.json['id']}/cancel",headers=writer).status_code==200
    assert ui("/notifications/webhooks",target=config[2]).status_code==303
    with patch.object(hooks,"post") as send:
        assert hooks.deliver_one(config) and not send.called

    def upload(name,auth):
        return client.post(url+"/files",headers=auth,data={"file":(BytesIO(b"sample"),name)})
    path="입력 자료/1월.csv"
    assert upload(path,writer).status_code==403
    assert upload("../x",uploader).status_code==400
    assert upload(path,uploader).status_code==201
    assert upload(path,uploader).status_code==409
    with patch.object(hooks.account_status,"configured",return_value=True), \
         patch.object(hooks.account_status,"status",return_value="DISABLED"):
        assert client.post(submit,headers=writer,json=request).status_code==403
    with patch.dict(os.environ, TRACEPILOT_API_WRITES="false"):
        assert client.post(submit,headers=writer,json=request).status_code==404
        assert client.get(run,headers=writer).status_code==200
    with db() as c:
        rows=c.execute("SELECT action,target,detail FROM workspace_audit WHERE action LIKE 'api_%'").fetchall()
        assert len(rows)==7,rows
        assert all(r["detail"]["token"] for r in rows) and "confidential" not in str(rows)
        c.execute("DELETE FROM workspace_share WHERE storage_id=%s",(space,))
    assert client.post(submit,headers=writer,json=request).status_code==401
    assert upload("other",uploader).status_code==401
    print("API isolation, scoped actions, quota reasons, concurrent replay, SSE and webhook subscriptions passed.")


if __name__=="__main__":
    main()

"""Run against a dedicated empty migrated PostgreSQL database; uses a mock model."""
import base64
import json
import os
import tempfile
import threading
import uuid
from io import BytesIO
from pathlib import Path

from flask import Flask, Response, request
from werkzeug.security import generate_password_hash
from werkzeug.serving import make_server

os.environ.update(USERS_JSON=json.dumps({u:generate_password_hash("pw") for u in ["alice","bob","operator"]}),
                  ADMIN_USERS_JSON='["operator"]', WORKER_SECRET=uuid.uuid4().hex, PUBLIC_ORIGIN="https://test", MODEL_IMAGE_INPUT="true", MODEL_ID="test-model",MODEL_KEY="test")
from service.app import app, db, token
from service import controller

provider = Flask("fixture")
observed = []
turn_requests = []
REFERENCED_FILE = '월별 자료/참고  "확인".txt'
FILE_SENTINEL = "reference read succeeded"
REFERENCED_IMAGE = '월별 자료/그림\u3000보기.gif'

legacy_sessions={}


@provider.route("/legacy",methods=["GET","POST"])
def legacy():
    from queue import Queue,Empty
    if request.headers.get("X-API-Key")!="legacy-fixture-key": return "",401
    if request.method=="GET":
        sid=str(uuid.uuid4())
        messages=legacy_sessions[sid]=Queue()
        def stream():
            try:
                yield f"event: endpoint\ndata: /legacy?session={sid}\n\n"
                while True:
                    try: yield "event: message\ndata: "+json.dumps(messages.get(timeout=1))+"\n\n"
                    except Empty: yield ": keepalive\n\n"
            finally: legacy_sessions.pop(sid,None)
        return Response(stream(),mimetype="text/event-stream")
    rpc=request.json
    if rpc["method"]=="notifications/initialized": return "",202
    if rpc["method"]=="initialize":
        result={"protocolVersion":"2024-11-05","capabilities":{"tools":{}},"serverInfo":{"name":"legacy","version":"1"}}
    elif rpc["method"]=="tools/list":
        result={"tools":[{"name":"legacy_echo","description":"Legacy echo","inputSchema":{"type":"object","properties":{}}}]}
    elif rpc["method"]=="tools/call": result={"content":[{"type":"text","text":"legacy SSE succeeded"}]}
    else: return "",400
    legacy_sessions[request.args["session"]].put({"jsonrpc":"2.0","id":rpc["id"],"result":result})
    return "",202


@provider.route("/mcp",methods=["POST","GET","DELETE"])
def example_mcp():
    if request.headers.get("Authorization")!="Bearer mcp-fixture-secret": return "",401
    if request.method=="GET": return "",405
    if request.method=="DELETE": return "",204
    rpc=request.json
    method=rpc["method"]
    if method=="initialize":
        return {"jsonrpc":"2.0","id":rpc["id"],"result":{"protocolVersion":"2025-06-18","capabilities":{"tools":{}},
                "serverInfo":{"name":"fixture","version":"1"}}},200,{"Mcp-Session-Id":"fixture-session"}
    assert request.headers.get("Mcp-Session-Id")=="fixture-session"
    assert request.headers.get("MCP-Protocol-Version")=="2025-06-18"
    if method=="notifications/initialized": return "",202
    if method=="tools/list":
        result={"tools":[{"name":"echo","description":"Fixture echo","inputSchema":{"type":"object","properties":{}}}]}
    elif method=="tools/call":
        result={"content":[{"type":"text","text":"remote MCP tool succeeded"}]}
    else: return "",400
    body=json.dumps({"jsonrpc":"2.0","id":rpc["id"],"result":result})
    return Response("event: message\ndata: "+body+"\n\n",mimetype="text/event-stream")


@provider.post("/agent")
def example_agent():
    rpc=request.json
    if request.headers.get("X-API-Key")!="agent-key": return "",401
    def reply(result):
        return {"jsonrpc":"2.0","id":rpc["id"],"result":result}
    if rpc["method"]=="message/send":
        return reply({"kind":"message","parts":[{"kind":"text","text":"normal reply"}]})
    assert rpc["method"]=="message/stream"
    results=[
        {"kind":"task","status":{"state":"working"}},
        {"kind":"artifact-update","artifact":{"artifactId":"out","parts":[{"kind":"text","text":"A2A "}] }},
        {"kind":"artifact-update","append":True,"artifact":{"artifactId":"out","parts":[{"kind":"text","text":"result"}]}},
        {"kind":"status-update","status":{"state":"completed"},"final":True}
    ]
    return Response(("data: "+json.dumps(reply(result))+"\n\n" for result in results),mimetype="text/event-stream")


@provider.post("/model")
def model():
    if request.json["messages"]==[{"role":"user","content":"DENIED_REQUEST"}]: return "fixture-private-body",403
    observed.append(request.json["messages"])
    if observed[-1][-1]["role"] == "user":
        turn_requests.append(request.json)
    def event(delta, finish=None):
        payload = {"id":"r","model":"test-model","object":"chat.completion.chunk","choices":[{"index":0,"delta":delta,"finish_reason":finish}]}
        return "data: "+json.dumps(payload)+"\n\n"
    latest=observed[-1][-1]
    if latest["role"]=="tool" and "legacy SSE succeeded" in json.dumps(latest):
        tool=next(t["function"] for t in request.json["tools"] if t["function"]["name"]=="a2a_message")
        agent=tool["parameters"]["properties"]["agent"]["enum"][0]
        call={"index":0,"id":"agent_call","type":"function","function":{"name":"a2a_message",
              "arguments":json.dumps({"agent":agent,"message":"run fixture"})}}
        return Response(event({"role":"assistant","tool_calls":[call]})+event({},"tool_calls")+"data: [DONE]\n\n",mimetype="text/event-stream")
    if latest["role"]=="tool" and "remote MCP tool succeeded" in json.dumps(latest):
        tool=next(t["function"]["name"] for t in request.json["tools"] if t["function"]["name"].endswith("__legacy_echo"))
        call={"index":0,"id":"legacy_echo","type":"function","function":{"name":tool,"arguments":"{}"}}
        return Response(event({"role":"assistant","tool_calls":[call]})+event({},"tool_calls")+"data: [DONE]\n\n",mimetype="text/event-stream")
    if latest["role"]=="user" and "FOLLOWUP_REQUEST" in json.dumps(latest):
        assert "A2A result" in json.dumps(latest)
        tool=next(t["function"]["name"] for t in request.json["tools"] if t["function"]["name"].endswith("__echo"))
        call={"index":0,"id":"remote_echo","type":"function","function":{"name":tool,"arguments":"{}"}}
        return Response(event({"role":"assistant","tool_calls":[call]})+event({},"tool_calls")+"data: [DONE]\n\n",mimetype="text/event-stream")
    if latest["role"]=="user" and "FIRST_REQUEST" in json.dumps(latest):
        assert "workspace-reports" in json.dumps(observed[-1])
        # The first parser choice fails; the next model call must receive its actual error.
        command="""python -c 'import json; json.load(open("raw.data"))'"""
        call={"index":0,"id":"try_json","type":"function","function":{"name":"bash","arguments":json.dumps({"command":command})}}
        return Response(event({"role":"assistant","tool_calls":[call]})+event({},"tool_calls")+"data: [DONE]\n\n",mimetype="text/event-stream")
    if latest["role"]=="tool" and "UnicodeDecodeError" in json.dumps(latest):
        mention='@"월별 자료/매출 집계.csv"'
        content=next(m["content"] for m in reversed(observed[-1]) if m["role"]=="user")
        assert isinstance(content,list) and any(part.get("type")=="image_url" and part["image_url"]["url"].startswith("data:image/") for part in content)
        text="".join(part.get("text","") for part in content)
        assert mention in text
        path, _ = json.JSONDecoder().raw_decode(text[text.index('@"월별 자료/참고')+1:])
        assert path == REFERENCED_FILE
        call={"index":0,"id":"read_reference","type":"function","function":{"name":"read","arguments":json.dumps({"path":path})}}
        return Response(event({"role":"assistant","tool_calls":[call]})+event({},"tool_calls")+"data: [DONE]\n\n",mimetype="text/event-stream")
    if latest["role"]=="tool" and FILE_SENTINEL in json.dumps(latest):
        layout_script=Path(__file__).resolve().parents[1]/"service"/"excel_layout.py"
        command=f"""python - <<'PYTHON'
import csv, json, os, subprocess, sys
import pandas as pd
from pathlib import Path

sources = ["월별 자료/매출 집계."+ext for ext in ("csv","xls","xlsx")]
with open(sources[0]) as source:
    columns, *rows = csv.reader(source)
rows.append(["Missing sample", float("nan")])
for ext, source in zip(["XLS","XLSX"], sources[1:]):
    layout = json.loads(subprocess.check_output([sys.executable, {str(layout_script)!r}, source]))
    sheet = next(sheet for sheet in layout["sheets"] if sheet["sheet"] == "매출")
    regions = sheet["occupied_regions"]
    assert [r["range"] for r in regions] == ["B3:C5","G3:H5","B8:C8"]
    assert regions[0]["sample"][0] == ["항목","금액"]
    assert "A1:C1" in layout["sheets"][0]["merged"]
    if ext == "XLSX":
        assert sheet["tables"]["Sales"] == "B3:C5"
    sales = pd.read_excel(source, sheet_name="매출", usecols="B:C", skiprows=2, nrows=2)
    rows.append([ext, int(sales["금액"].sum())])
for source in ["raw.data","orders.json","orders.jsonl"]:
    with open(source,"rb") as stream:
        prefix=stream.read(4)
    if prefix==b"PAR1":
        total=int(pd.read_parquet(source)["sales"].sum())
    else:
        text=Path(source).read_text()
        try: records=json.loads(text)["orders"]
        except json.JSONDecodeError: records=[json.loads(line) for line in text.splitlines()]
        total=sum(record["sales"] for record in records)
    rows.append([source,total])
    sources.append(source)
paths=sorted(Path("지역 자료").rglob("sales.json"))
assert len(paths)==2 and Path("지역 자료/대기").is_dir()
regional=sum(json.loads(p.read_text())["sales"] for p in paths)
spec=dict(title="지역 실적",summary="합계 "+str(regional),sections=[dict(heading="지역별 실적",columns=["경로","금액"],
    rows=[[str(p),json.loads(p.read_text())["sales"]] for p in paths])],sources=list(map(str,paths)))
with open("지역 자료/결과.html","w") as output:
    subprocess.run([sys.executable,{str(layout_script.with_name("html_report.py"))!r}],input=json.dumps(spec),text=True,stdout=output,check=True)
Path("summary.md").write_text("# Summary")
with open(os.environ["WORKSPACE_RESPONSE"],"w") as out:
    json.dump(dict(question="Period?",options=["Month","Year"],images=["icon.gif"]),out)
with open("report.json","w") as out:
    json.dump(dict(title="Sales",sources=sources,method="매출!B3:C5 금액 합계",columns=columns,rows=rows),out)
PYTHON"""
        call = {"index":0,"id":"call_data","type":"function","function":{"name":"bash","arguments":json.dumps({"command":command})}}
        return Response(event({"role":"assistant","tool_calls":[call]})+event({},"tool_calls")+"data: [DONE]\n\n",mimetype="text/event-stream")
    usage = {"choices": [], "usage": {"prompt_tokens": 5000, "prompt_tokens_details": {"cached_tokens": 0 if len(turn_requests)==1 else 4096}}}
    return Response(event({"role":"assistant","content":"fixture answer"})+event({},"stop")+"data: "+json.dumps(usage)+"\n\ndata: [DONE]\n\n",mimetype="text/event-stream")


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
        return {"Accept-Language":"ko", "Origin":"https://test","Authorization":"Basic "+base64.b64encode((user+":pw").encode()).decode()}
    alice,bob=headers("alice"),headers("bob")
    assert client.post("/settings/memory",headers=alice,data={"action":"save","scope":"personal","body":"Smoke memory note"}).status_code==302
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
    remote={"kind":"servers","transport":"http","label":"Remote MCP","url":os.environ["MODEL_URL"].replace("/model","/mcp"),
            "token":"mcp-fixture-secret","new_chats":"1"}
    assert client.post(page+"shared/test",headers=operator,data={**remote,"token":"wrong"}).status_code==422
    proof=client.post(page+"shared/test",headers=operator,data=remote).get_json()["id"]
    assert client.post(page+"shared",headers=operator,data={**remote,"proof":proof}).status_code==302
    assert client.post(page+"personal/test",headers=alice,data=remote).status_code==400
    assert b"Remote MCP" in client.get(page+"shared",headers=operator).data
    legacy_config={"type":"sse","url":remote["url"].replace("/mcp","/legacy"),"authHeader":"X-API-Key"}
    legacy_form={"kind":"servers","label":"Legacy docs","token":"legacy-fixture-key","new_chats":"1","mcp_json":json.dumps(legacy_config)}
    assert client.post(page+"shared/test",headers=operator,data={**legacy_form,"token":"wrong"}).status_code==422
    proof=client.post(page+"shared/test",headers=operator,data=legacy_form).get_json()["id"]
    assert client.post(page+"shared",headers=operator,data={**legacy_form,"proof":proof}).status_code==302
    assert client.post(page+"shared/test",headers=operator,data={**legacy_form,"mcp_json":"{}"}).status_code==400
    agent_url=remote["url"].replace("/mcp","/agent")
    agent={"kind":"agents","label":"Peer","url":agent_url,"auth_header":"X-API-Key","token":"agent-key","new_chats":"1"}
    assert client.post(page+"shared/test",headers=operator,data=agent).status_code==200
    agent["a2a_json"]=json.dumps({"type":"stream","url":agent_url,"authHeader":"X-API-Key"})
    assert client.post(page+"shared/test",headers=operator,data={**agent,"token":"wrong"}).status_code==422
    proof=client.post(page+"shared/test",headers=operator,data=agent).get_json()["id"]
    assert client.post(page+"shared",headers=operator,data={**agent,"proof":proof}).status_code==302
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
    # Administrators cannot add files to someone else's workspace; the owner does, and they may view and delete.
    assert client.post(f"/storage/{store}/files",headers=operator,data={"file":(BytesIO(b"demo"),"new.txt")}).status_code==404
    assert client.post(f"/storage/{store}/files",headers=alice,data={"file":(BytesIO(b"demo"),"new.txt")}).status_code==302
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
        os.environ.update(WORKSPACE_ROOT=workspace, PRIVATE_WORKSPACE_MOUNT="1")
        for prompt in ["FIRST_REQUEST","FOLLOWUP_REQUEST"]:
            if prompt=="FIRST_REQUEST":
                import xlwt
                from openpyxl import Workbook
                from openpyxl.worksheet.table import Table
                import pyarrow as pa
                import pyarrow.parquet as pq
                parquet=BytesIO()
                pq.write_table(pa.table({"sales":[17,24]}),parquet)
                for name,data in [("raw.data",parquet.getvalue()),("orders.json",b'{"orders":[{"sales":10},{"sales":20}]}'),
                                  ("orders.jsonl",b'{"sales":4}\n{"sales":6}\n')]:
                    assert client.post(f"/storage/{store}/files",headers=alice,data={"file":(BytesIO(data),name)}).status_code==302
                for region,value in [("서울",12),("부산",23)]:
                    assert client.post(f"/storage/{store}/files",headers=alice,data={"directory":"지역 자료/대기",
                        "file":(BytesIO(json.dumps({"sales":value}).encode()),f"지역 자료/{region}/sales.json")}).status_code==302
                paths=client.get(f"/storage/{store}/search",query_string={"folders":"1","q":"지역 자료"},headers=alice).json
                assert "지역 자료/" in paths and "지역 자료/부산/" in paths and "지역 자료/대기/" in paths
                binary=xlwt.Workbook()
                binary.add_sheet("안내").write_merge(0,0,0,2,"월간 보고서")
                legacy_sheet=binary.add_sheet("매출")
                modern=Workbook()
                modern.active.title="안내"
                modern.active.merge_cells("A1:C1")
                modern.active["A1"]="월간 보고서"
                modern_sheet=modern.create_sheet("매출")
                for r,c,value in [(3,2,"항목"),(3,3,"금액"),(4,2,"A"),(5,2,"B"),
                                   (3,7,"목표"),(3,8,"금액"),(4,7,"A"),(5,7,"B"),(4,8,500),(5,8,900),
                                   (8,2,"전체 요약"),(8,3,1400)]:
                    legacy_sheet.write(r-1,c-1,value)
                    modern_sheet.cell(r,c,value)
                legacy_sheet.write(3,2,15)
                legacy_sheet.write(4,2,27)
                modern_sheet["C4"]=30
                modern_sheet["C5"]=45
                modern_sheet.add_table(Table(displayName="Sales",ref="B3:C5"))
                for ext,book in [("xls",binary),("xlsx",modern)]:
                    data=BytesIO()
                    book.save(data)
                    data.seek(0)
                    assert client.post(f"/storage/{store}/files",headers=alice,
                        data={"file":(data,"월별 자료/매출 집계."+ext)}).status_code==302
                assert client.post(f"/storage/{store}/files",headers=alice,data={"file":(BytesIO(b"month,sales\nJan,10\n"),"월별 자료/매출 집계.csv")}).status_code==302
                for name, content in [("월별 자료/notes.txt", FILE_SENTINEL.encode()), (REFERENCED_IMAGE, gif)]:
                    assert client.post(f"/storage/{store}/files",headers=alice,data={"file":(BytesIO(content),name)}).status_code==302
                folder, _, name = REFERENCED_FILE.rpartition("/")
                assert manage("rename",folder=folder,source="notes.txt",name=name).status_code==302
                files = client.get(f"/storage/{store}/search", query_string={"folders":1,"q":"매출 집계"}, headers=alice)
                assert "월별 자료/매출 집계.xlsx" in files.get_json()
                assert client.post(path,data={"key":str(uuid.uuid4()),"prompt":'/reasoning high'},headers=alice).status_code==400
                references = ' '.join('@'+json.dumps(name,ensure_ascii=False) for name in (
                    REFERENCED_FILE, REFERENCED_IMAGE, *("월별 자료/매출 집계."+ext for ext in ("csv","xls","xlsx"))
                ))
                assert client.post(path,data={"key":str(uuid.uuid4()),"prompt":references+" 매출 합계를 계산해 줘. "+prompt},headers=alice).status_code==302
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
                data={"choice":"Month","note":'@agent:"Peer" '+prompt}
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
                table = client.get(f"/runs/{rid}/preview?path=report.json", headers=alice)
                assert table.status_code == 200 and b"<td>Missing sample</td><td></td>" in table.data
                preview=f"/runs/{rid}/preview?path=summary.md"
                assert b"<h1>Summary</h1>" in client.get(preview,headers=alice).data
                assert client.get(preview,headers=bob).status_code==404
            controller.tick(None,CompletedJobs())
            if prompt=="FIRST_REQUEST":
                assert b"<h1>Summary</h1>" in client.get(preview,headers=alice).data
                url=f"/runs/{rid}/preview"
                query={"path":"지역 자료/결과.html"}
                html=client.get(url,query_string=query,headers=alice)
                assert "합계 35".encode() in html.data and b"<table>" in html.data
                assert "HTML 다운로드".encode() in html.data
                assert client.get(url,query_string=query,headers=bob).status_code==404
                downloaded=client.get(url,query_string={**query,"download":"1"},headers=alice)
                assert downloaded.data.startswith(b"<!doctype html>") and "attachment" in downloaded.headers["Content-Disposition"]
            assert b"fixture answer" in client.get(path,headers=alice).data
        first, followup = turn_requests
        system=json.dumps(first["messages"][0],ensure_ascii=False)
        assert "Smoke memory note" in system and "memory_suggestions" in system
        assert first["stream_options"]["include_usage"] is True
        assert first["tools"] == followup["tools"]
        assert followup["messages"][:len(first["messages"])] == first["messages"]
        # A rename between turns is reported in the new user prompt, never the cached prefix.
        # The chat's own earlier writes are not reported as outside changes.
        note=followup["messages"][-1]["content"]
        note=note if isinstance(note,str) else "".join(part.get("text","") for part in note)
        assert "[Workspace note]" in note, note
        assert note.endswith('[["removed", "icon.gif"], ["added", "renamed.gif"]].'), note
        with db() as c:
            saved = c.execute("SELECT report FROM analysis_run WHERE id=%s", (report_id,)).fetchone()["report"]
            assert ["Missing sample", None] in saved["rows"]
            for run_id, expected in [(report_id, 0), (rid, 4096)]:
                calls = c.execute("""SELECT * FROM model_call_usage WHERE run_id=%s
                                     ORDER BY call_number""",(run_id,)).fetchall()
                assert calls[-1]["prompt_tokens"] == 5000 and calls[-1]["cached_tokens"] == expected
                assert calls[0]["cached_tokens"] is None
                assert all(call["first_output_ms"] is not None for call in calls)
        report=client.get(f"/storage/{store}/download?path=report.json",headers=alice)
        assert report.status_code==200 and json.loads(report.data)["rows"][-5:]==[["XLS",42],["XLSX",75],["raw.data",41],["orders.json",30],["orders.jsonl",10]]
        assert "도구 오류".encode() in client.get(path,headers=alice).data
        assert b'class="command"' in client.get(path,headers=alice).data
        assert "FIRST_REQUEST" in json.dumps(observed[-1])
        assert "FOLLOWUP_REQUEST" in json.dumps(observed[-1])
        assert "remote MCP tool succeeded" in json.dumps(observed[-1])
        assert "legacy SSE succeeded" in json.dumps(observed[-1])
        assert "A2A result" in json.dumps(observed[-1][-1])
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
    assert client.post(path,data={"key":str(uuid.uuid4()),"prompt":"DENIED_REQUEST"},headers=alice).status_code==302
    with db() as c: denied=c.execute("SELECT id FROM claim_analysis()").fetchone()["id"]
    response=client.post(f"/internal/{denied}/v1/chat/completions",headers={"Authorization":"Bearer "+token(denied)},
                         json={"messages":[{"role":"user","content":"DENIED_REQUEST"}]})
    assert response.status_code==403 and b"fixture-private-body" not in response.data
    controller.tick(None,CompletedJobs())
    failure=client.get(path,headers=alice).data
    assert "모델 서버가 HTTP 403".encode() in failure and b"fixture-private-body" not in failure
    with db() as c:
        c.execute("UPDATE analysis_session SET expires_at=now() WHERE id=%s",(path.split("/")[-1],))
    controller.tick(None,CompletedJobs())
    assert client.get(path,headers=alice).status_code==404
    assert digest in client.get(pub,headers=alice).data
    print("Two-turn worker, owner isolation, publication and expiry passed.")


if __name__=="__main__": main()

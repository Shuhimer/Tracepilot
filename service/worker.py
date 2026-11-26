"""Entry point inside a single sandbox; all remote credentials are run-scoped."""
import json
import hashlib
import time
import urllib.parse
import os
from pathlib import Path
import subprocess
import tempfile
import urllib.request

base = os.environ["RUN_URL"]
auth = {"Authorization":"Bearer "+os.environ["RUN_TOKEN"]}


def call(path, data=None):
    req = urllib.request.Request(base+path, data=json.dumps(data).encode() if data is not None else None,
                                 headers={**auth,"Content-Type":"application/json"})
    with urllib.request.urlopen(req,timeout=60) as response:
        return response.read()


def transfer(name,method,data=None):
    req=urllib.request.Request(base+"/file?"+urllib.parse.urlencode({"path":name}),method=method,data=data,headers=auth)
    with urllib.request.urlopen(req,timeout=60) as response: response.read()


def main():
    task = json.loads(call("/input"))
    mount=Path(os.environ.get("WORKSPACE_ROOT","/workspace"))
    with tempfile.TemporaryDirectory(dir=mount) as work, tempfile.TemporaryDirectory() as tmp:
        root=Path(work)
        original={}
        for folder in task.get("folders", []):
            (root/folder).mkdir(parents=True,exist_ok=True)
        for entry in task["files"]:
            name=entry["path"]
            path=root/name
            if path.is_absolute() and not path.resolve().is_relative_to(root): raise ValueError("invalid file path")
            path.parent.mkdir(parents=True,exist_ok=True)
            data=call("/file?"+urllib.parse.urlencode({"path":name}))
            path.write_bytes(data)
            original[name]=hashlib.sha256(data).digest()
        if task.get("legacy_path") is not None and "input.csv" not in original:
            (root/"input.csv").write_text(task["legacy_path"])
        report_path=root/"report.json"
        home = Path(tmp)
        agent = home/".pi/agent"
        agent.mkdir(parents=True)
        models = {"providers":{"service":{"baseUrl":base+"/v1","api":"openai-completions",
                  "apiKey":"$RUN_TOKEN","models":[{"id":os.environ["MODEL_ID"]}]}}}
        (agent/"models.json").write_text(json.dumps(models))
        history = home/"history.jsonl"
        if task["transcript"]:
            header, sep, entries = task["transcript"].partition("\n")
            session_header=json.loads(header)
            if session_header.get("type")!="session": raise ValueError("invalid session header")
            session_header["cwd"]=str(root)
            history.write_text(json.dumps(session_header)+sep+entries)
        instruction = ("현재 디렉터리는 사용자의 개인 저장공간이다. 파일을 확인한 뒤 요청에 맞게 분석한다. 결과 표가 있으면 report.json에 "
                       '{"title":"제목","columns":["열 이름"],"rows":[["값"]]} 형식으로 작성한다. '
                       "최대 50열, 5000행. 한국어로 분석 결과를 답한다.")
        instruction += (' 웹에 사진이나 차트를 표시하거나 사용자에게 선택을 요청할 때는 환경변수 WORKSPACE_RESPONSE가 '
                        '가리키는 파일에 JSON을 쓴다. 예: {"images":["매출.png"],"question":"집계 단위는?",'
                        '"options":["월별","분기별"]}. 이미지는 현재 공간의 PNG/JPEG/GIF/WebP 상대경로이며 최대 8개다. '
                        '필요한 필드만 쓴다. 질문에는 2~8개의 서로 다른 선택지를 주고 사용자 답변을 기다린다.')
        response_path = home/"response.json"
        answer=[]
        pending=[]
        last=time.monotonic()

        def emit(kind,body):
            if body: call("/event",{"kind":kind,"body":body[:16000]})

        def flush():
            if pending:
                emit("text","".join(pending))
                pending.clear()

        with subprocess.Popen(["pi","--offline","-p","--mode","json","--no-extensions","--no-skills","--session",str(history),
                              "--model","service/"+os.environ["MODEL_ID"],"--append-system-prompt",instruction,
                              "--",task["prompt"]],cwd=root,env={**os.environ,"HOME":tmp,"WORKSPACE_RESPONSE":str(response_path),"PI_CODING_AGENT_DIR":str(agent)},
                              stdout=subprocess.PIPE,text=True) as proc:
            for line in proc.stdout:
                event=json.loads(line)
                kind=event.get("type")
                if kind=="message_update":
                    update=event.get("assistantMessageEvent",{})
                    if update.get("type")=="text_delta":
                        pending.append(update["delta"])
                        if time.monotonic()-last>0.35:
                            flush()
                            last=time.monotonic()
                elif kind=="message_end" and event["message"].get("role")=="assistant":
                    flush()
                    msg=event["message"]
                    if msg.get("stopReason")=="error": raise RuntimeError("Model request failed")
                    answer.extend(x["text"] for x in msg.get("content",[]) if x["type"]=="text")
                elif kind=="tool_execution_start":
                    flush()
                    args=event.get("args",{})
                    emit("tool",event["toolName"]+" "+str(args.get("command") or args.get("path") or ""))
                elif kind=="tool_execution_end":
                    emit("output","".join(x["text"] for x in event.get("result",{}).get("content",[]) if x["type"]=="text"))
            flush()
            if proc.wait(): raise RuntimeError("analysis failed")
        current=set()
        for path in root.rglob("*"):
            if path.is_symlink() or not path.is_file(): continue
            name=path.relative_to(root).as_posix()
            current.add(name)
            if path.stat().st_size>8*1024*1024: raise ValueError("workspace file too large")
            data=path.read_bytes()
            if original.get(name)!=hashlib.sha256(data).digest():
                transfer(name,"PUT",data)
        for name in original.keys()-current:
            transfer(name,"DELETE")
        if history.stat().st_size > 5_000_000 or (report_path.exists() and report_path.stat().st_size > 500_000):
            raise ValueError("result too large")
        report = json.loads(report_path.read_text()) if report_path.is_file() and not report_path.is_symlink() and original.get("report.json")!=hashlib.sha256(report_path.read_bytes()).digest() else None
        interaction = {}
        if response_path.is_file() and not response_path.is_symlink() and response_path.stat().st_size <= 16384:
            try:
                interaction = json.loads(response_path.read_text())
            except (UnicodeError, ValueError):
                pass
        folders = [p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_dir() and not p.is_symlink()]
        call("/result", {"answer":"\n".join(answer).strip() or "분석 완료","transcript":history.read_text(),"report":report,"interaction":interaction,"folders":folders})


if __name__ == "__main__":
    main()

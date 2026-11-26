"""Entry point inside a single sandbox; all remote credentials are run-scoped."""
import json
import hashlib
import re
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


def sync_previews(root, original, sent):
    """Snapshot changed, renderable artifacts at tool boundaries."""
    current = {}
    for path in sorted(root.rglob("*")):
        name = path.relative_to(root).as_posix()
        suffix = path.suffix.lower()
        if name != "report.json" and suffix not in (".md",".markdown",".png",".jpg",".jpeg",".webp",".gif"):
            continue
        if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(root): continue
        limit = 500000 if name=="report.json" else 128000 if suffix in (".md",".markdown") else 2*1024*1024
        if path.stat().st_size > limit: continue
        data = path.read_bytes()
        digest = hashlib.sha256(data).digest()
        if original.get(name)==digest: continue
        current[name] = digest
        if sent.get(name)!=digest:
            req=urllib.request.Request(base+"/preview?"+urllib.parse.urlencode({"path":name}),data=data,method="PUT",headers=auth)
            with urllib.request.urlopen(req,timeout=60): pass
        if len(current)>=16: break
    for name in sent.keys()-current.keys():
        req=urllib.request.Request(base+"/preview?"+urllib.parse.urlencode({"path":name}),method="DELETE",headers=auth)
        with urllib.request.urlopen(req,timeout=60): pass
    return current


def package_path(source, target):
    path=Path(source)
    if not path.is_absolute() or not path.exists():
        raise ValueError("Configured package is unavailable")
    if path.suffix!=".tgz":
        return path
    # A selected catalog archive is installed in the run's private directory.
    subprocess.run(["npm","install","--offline","--ignore-scripts","--no-audit","--no-fund",
                    "--prefix",str(target),"--",str(path)],check=True,timeout=90,
                   env={**os.environ,"npm_config_cache":str(target/"cache")})
    dependencies=json.loads((target/"package.json").read_text())["dependencies"]
    name,=dependencies
    return target/"node_modules"/name


def image_arguments(prompt,root,files):
    """Attach only explicitly referenced images from the workspace manifest."""
    arguments=[]
    for match in re.finditer(r'(?:^|\s)@(?:"([^"]+)"|([^\s"]+))',prompt):
        name=match.group(1) or match.group(2)
        path=root/name
        if name in files and path.suffix.lower() in {".png",".jpg",".jpeg",".gif",".webp"}:
            argument="@"+str(path.resolve())
            if argument not in arguments: arguments.append(argument)
    return arguments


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
        input_versions=original.copy()
        if task.get("legacy_path") is not None and "input.csv" not in original:
            (root/"input.csv").write_text(task["legacy_path"])
            input_versions["input.csv"]=hashlib.sha256((root/"input.csv").read_bytes()).digest()
        report_path=root/"report.json"
        home = Path(tmp)
        agent = home/".pi/agent"
        agent.mkdir(parents=True)
        runtime=task.get("runtime",{})
        model_id=runtime.get("model") or os.environ["MODEL_ID"]
        extensions=[]
        for index,package in enumerate(runtime.get("packages",[])):
            path=package_path(package,home/f"package-{index}")
            extensions.extend(["-e",str(path)])
        if runtime.get("agents"):
            extensions.extend(["-e",str(Path(__file__).resolve().with_name("a2a.js"))])
        if runtime.get("servers"):
            (agent/"mcp.json").write_text(json.dumps({"mcpServers":runtime["servers"]}))
            extensions.extend(["-e","builtin:mcp"])
        vision=runtime.get("image_input",False)
        model_config={"id":model_id,"input":["text","image"] if vision else ["text"]}
        if vision:
            model_config["inputLimits"]={"images":{"resize":{"maxBytes":768*1024}}}
        image_args=image_arguments(task["prompt"],root,original) if vision else []
        models = {"providers":{"service":{"baseUrl":base+"/v1","api":"openai-completions",
                  "apiKey":"$RUN_TOKEN","models":[model_config]}}}
        (agent/"models.json").write_text(json.dumps(models))
        history = home/"history.jsonl"
        if task["transcript"]:
            header, sep, entries = task["transcript"].partition("\n")
            session_header=json.loads(header)
            if session_header.get("type")!="session": raise ValueError("invalid session header")
            session_header["cwd"]=str(root)
            history.write_text(json.dumps(session_header)+sep+entries)
        instruction = ("현재 디렉터리는 사용자의 개인 저장공간이다. 파일 참조에서 앞의 @와 경로를 감싸는 따옴표는 표시용이다. 공백을 포함한 경로 전체를 하나의 파일명으로 사용한다. 파일 분석 요청은 샌드박스에서 Python 코드를 작성하고 실행하여 실제 데이터로 답한다. "
                       "먼저 요청한 파일의 경로와 실제 형식(헤더, 텍스트 인코딩, 컨테이너 구조)을 확인하고 형식에 맞는 파서를 고른다. "
                       "Excel은 pandas.ExcelFile로 시트명을 확인하고 필요한 시트와 열을 읽는다. BIFF .xls는 xlrd, .xlsx/.xlsm은 openpyxl을 사용한다. "
                       "확장자와 내용이 다르면 확인한 실제 형식으로 읽는다. 파일 안의 매크로나 프로그램은 실행하지 않는다. "
                       "파싱에 실패하면 구체적인 오류와 필요한 조치를 알려 주고 읽지 못한 값은 추정하지 않는다. 결과 표가 있으면 report.json에 "
                       '{"title":"제목","columns":["열 이름"],"rows":[["값"]]} 형식으로 작성한다. '
                       "최대 50열, 5000행. 보고서나 차트 요청은 도구로 report.json을 실제 저장하고, 서술형 보고서는 report.md를 저장한다. 채팅에는 결론만 간단히 한국어로 답한다.")
        layout_script=Path(__file__).resolve().with_name("excel_layout.py")
        instruction += (f" Excel 분석은 먼저 python {layout_script} '파일 경로'로 모든 시트의 셀 영역 후보·예시·병합·명시된 표를 확인한다. "
                        "한 시트에는 좌우 또는 상하로 여러 표, 메모, 요약, 수식, 차트가 섞일 수 있다. 후보는 빈 셀로 나눈 추정치다. "
                        "제목과 헤더가 바뀌거나 소계가 반복되면 붙어 있는 영역도 직접 읽어 분리하고, 희소한 표는 이어지는지 확인한다. "
                        "집계는 필요한 시트와 범위만 골라 실행하고 보고서 method에 시트명·셀 주소와 합계행 처리 방식을 남긴다. "
                        "범위의 의미가 불분명해 결과가 달라질 때는 후보를 제시하고 사용자에게 묻는다.")
        instruction += (' 차트는 기존 표의 열 이름만 참조한다: chart={"type":"bar","x":"지역","y":"매출"}. '
                        'bar(범주별 한 행), line(행 순서), scatter(숫자 X/Y), pie/donut(비음수), '
                        'histogram(Y만), box(Y와 선택 X). Y는 JSON 숫자. 차트 코드나 데이터 복제는 필요 없다.')
        instruction += (' 보고서 JSON에 실제 분석에 사용한 입력 파일 상대경로 배열 sources와 '
                        '집계 방식·필터를 설명하는 문자열 method를 포함한다.')
        instruction += (' 웹에 사진이나 차트를 표시하거나 사용자에게 선택을 요청할 때는 환경변수 WORKSPACE_RESPONSE가 '
                        '가리키는 파일에 JSON을 쓴다. 예: {"images":["매출.png"],"question":"집계 단위는?",'
                        '"options":["월별","분기별"]}. 이미지는 현재 공간의 PNG/JPEG/GIF/WebP 상대경로이며 최대 8개다. '
                        '필요한 필드만 쓴다. 질문에는 2~8개의 서로 다른 선택지를 주고 사용자 답변을 기다린다.')
        if vision:
            instruction += " 이미지 내용을 묻는 요청은 첨부된 이미지를 보고 분석한다. 첨부되지 않은 이미지가 필요하면 워크스페이스의 해당 경로를 read 도구로 읽는다."
        else:
            instruction += " 현재 모델에는 이미지 입력이 설정되지 않았다. 시각적 해석이 필요하면 이미지 입력을 지원하는 모델을 안내한다. 크기나 형식처럼 Python으로 측정 가능한 값은 직접 확인한다."
        response_path = home/"response.json"
        previews={}
        answer=[]
        pending=[]
        last=time.monotonic()

        def emit(kind,body):
            if body: call("/event",{"kind":kind,"body":body[:16000]})

        def flush():
            if pending:
                emit("text","".join(pending))
                pending.clear()

        with subprocess.Popen(["pi","--offline","-p","--mode","json","--no-extensions","--no-skills",*extensions,"--session",str(history),
                              "--model","service/"+model_id,"--append-system-prompt",instruction,*image_args],cwd=root,env={**os.environ,"HOME":tmp,"TRACEPILOT_AGENTS":json.dumps(runtime.get("agents",{})),"WORKSPACE_RESPONSE":str(response_path),"PI_CODING_AGENT_DIR":str(agent)},
                              stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True,encoding="utf-8") as proc:
            # Pi interprets positional arguments starting with @ as file attachments.
            proc.stdin.write(task["prompt"])
            proc.stdin.close()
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
                    previews=sync_previews(root,original,previews)
                    emit("output","".join(x["text"] for x in event.get("result",{}).get("content",[]) if x["type"]=="text"))
            flush()
            if proc.wait(): raise RuntimeError("analysis failed")
        sync_previews(root,original,previews)
        current=set()
        generated_images=[]
        changed_files=[]
        for path in root.rglob("*"):
            if path.is_symlink() or not path.is_file(): continue
            name=path.relative_to(root).as_posix()
            current.add(name)
            if path.stat().st_size>8*1024*1024: raise ValueError("workspace file too large")
            data=path.read_bytes()
            if original.get(name)!=hashlib.sha256(data).digest():
                changed_files.append({"path":name,"action":"수정" if name in original else "생성"})
                transfer(name,"PUT",data)
                if path.suffix.lower() in (".png",".jpg",".jpeg",".gif",".webp"):
                    generated_images.append(name)
        for name in original.keys()-current:
            changed_files.append({"path":name,"action":"삭제"})
            transfer(name,"DELETE")
        if history.stat().st_size > 5_000_000 or (report_path.exists() and report_path.stat().st_size > 500_000):
            raise ValueError("result too large")
        report = json.loads(report_path.read_text()) if report_path.is_file() and not report_path.is_symlink() and original.get("report.json")!=hashlib.sha256(report_path.read_bytes()).digest() else None
        if isinstance(report,dict):
            names=report.pop("sources",[])
            sources=[{"path":n,"sha256":input_versions[n].hex()} for n in sorted(input_versions)
                     if isinstance(names,list) and n in names]
            method=report.pop("method","")
            report["basis"]={"sources":sources,"model":model_id,"files":sorted(changed_files,key=lambda f:f["path"]),
                             "method":method[:4000] if isinstance(method,str) else ""}
        interaction = {}
        if response_path.is_file() and not response_path.is_symlink() and response_path.stat().st_size <= 16384:
            try:
                interaction = json.loads(response_path.read_text())
            except (UnicodeError, ValueError):
                pass
        if not isinstance(interaction,dict): interaction={}
        images=interaction.get("images")
        declared=[item for item in images if isinstance(item,str)] if isinstance(images,list) else []
        interaction["images"]=list(dict.fromkeys(declared+sorted(generated_images)))[:8]
        folders = [p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_dir() and not p.is_symlink()]
        call("/result", {"answer":"\n".join(answer).strip() or "분석 완료","transcript":history.read_text(),"report":report,"interaction":interaction,"folders":folders})


if __name__ == "__main__":
    main()

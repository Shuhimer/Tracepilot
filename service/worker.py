"""Entry point inside a single sandbox; all remote credentials are run-scoped."""
import json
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


def main():
    task = json.loads(call("/input"))
    root = Path(os.environ.get("WORKSPACE_ROOT","/workspace")) / str(task["sid"])
    root.mkdir(exist_ok=True)
    (root/"input.csv").write_text(task["csv_text"])
    report_path = root/"report.json"
    report_path.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        agent = home/".pi/agent"
        agent.mkdir(parents=True)
        models = {"providers":{"service":{"baseUrl":base+"/v1","api":"openai-completions",
                  "apiKey":"$RUN_TOKEN","models":[{"id":os.environ["MODEL_ID"]}]}}}
        (agent/"models.json").write_text(json.dumps(models))
        history = home/"history.jsonl"
        if task["transcript"]:
            history.write_text(task["transcript"])
        instruction = ("현재 디렉터리의 input.csv를 분석한다. 결과 표가 있으면 report.json에 "
                       '{"title":"제목","columns":["열 이름"],"rows":[["값"]]} 형식으로 작성한다. '
                       "최대 50열, 5000행. 한국어로 분석 결과를 답한다.")
        run = subprocess.run(["pi","--offline","-p","--no-extensions","--no-skills","--session",str(history),
                              "--model","service/"+os.environ["MODEL_ID"],"--append-system-prompt",instruction,
                              "--",task["prompt"]],cwd=root,env={**os.environ,"HOME":tmp,"PI_CODING_AGENT_DIR":str(agent)},
                             capture_output=True,text=True,timeout=840,check=True)
        if history.stat().st_size > 5_000_000 or (report_path.exists() and report_path.stat().st_size > 500_000):
            raise ValueError("result too large")
        report = json.loads(report_path.read_text()) if report_path.exists() else None
        call("/result", {"answer":run.stdout.strip(),"transcript":history.read_text(),"report":report})


if __name__ == "__main__":
    main()

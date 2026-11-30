"""Opt-in public A2A check using Chromium, real Pi, a fixture model and a dedicated migrated DB."""
import json
import os
import re
import subprocess
import sys
import tempfile

from flask import Flask, Response, request
from playwright.sync_api import sync_playwright
from smoke import CompletedJobs, app, controller, db, serve, token

model = Flask("public-a2a-model")
received = []


@model.post("/model")
def summarize():
    content = request.json["messages"][-1]["content"]
    if isinstance(content, list):
        content = "".join(p.get("text","") for p in content)
    replies = json.loads(content.split("Use the selected agents' results when answering. Answer in the user’s language.\n")[-1])
    text = replies[0]["text"]
    assert "Immersive Commons community presentations" in text
    count = int(re.search(r'"count":(\d+)', text)[1])
    received.append(count)
    answer = f"공개 발표 {count}건을 조회했습니다."
    event = {"choices":[{"index":0,"delta":{"role":"assistant","content":answer},"finish_reason":"stop"}]}
    return Response("data: "+json.dumps(event)+"\n\ndata: [DONE]\n\n",mimetype="text/event-stream")


def main():
    host = serve(app)
    os.environ.update(PUBLIC_ORIGIN=host, MODEL_URL=serve(model)+"/model")
    with tempfile.TemporaryDirectory() as blobs, tempfile.TemporaryDirectory() as workspace, sync_playwright() as pw:
        os.environ.update(BLOB_ROOT=blobs, WORKSPACE_ROOT=workspace)
        browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH"), args=["--no-sandbox"])
        page = browser.new_page(http_credentials={"username":"operator","password":"pw"}, locale="ko")
        page.goto(host+"/settings/connections/shared?new=agents")
        page.locator('[name=label]').fill("발표 목록")
        page.locator('[name=url]').fill("https://www.immersivecommons.com/api/a2a")
        page.locator('[name=capability]').fill("ic_presentations_list")
        page.locator('#toggle-a2a-json').click()
        assert json.loads(page.locator('[name=a2a_json]').input_value())["capability"]=="ic_presentations_list"
        page.locator('#test-connection').click()
        page.get_by_role("button",name="연결 등록").click(timeout=60000)
        page.locator('.connection-card').filter(has_text="발표 목록").wait_for()
        page.goto(host+"/")
        prompt = page.get_by_role("textbox",name="메시지",exact=True)
        prompt.fill("@발표")
        page.get_by_role("option",name="에이전트 · 발표 목록").click()
        prompt.press("End")
        prompt.press_sequentially(" list presentations")
        prompt.press("Enter")
        page.wait_for_url("**/sessions/*")
        with db() as c:
            rid = c.execute("SELECT id FROM claim_analysis()").fetchone()["id"]
        subprocess.run([sys.executable,"-m","service.worker"],check=True,timeout=120,
                       env={**os.environ,"RUN_URL":host+"/internal/"+str(rid),"RUN_TOKEN":token(rid)})
        controller.tick(None,CompletedJobs())
        assert len(received)==1
        page.reload()
        page.get_by_text(f"공개 발표 {received[0]}건을 조회했습니다.",exact=True).first.wait_for()
        print(f"Public A2A registration, Pi delegation and browser answer passed ({received[0]} presentations).")
        browser.close()


if __name__=="__main__":
    main()

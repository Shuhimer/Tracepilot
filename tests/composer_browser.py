"""Chromium regression check against a local web server and dedicated migrated test DB."""
import base64
import json
import os
import tempfile
from io import BytesIO

os.environ["A2A_AGENTS_JSON"] = json.dumps({"review":{"label":"검토 담당","url":"http://localhost/review"}})
os.environ["MODELS_JSON"] = json.dumps({"fast":{"label":"빠른 모델","id":"fast","url":"http://localhost/model"}})
from smoke import app, db, serve
from playwright.sync_api import sync_playwright


def main():
    host = serve(app)
    os.environ["PUBLIC_ORIGIN"] = host
    client = app.test_client()
    headers = {"Origin":host, "Authorization":"Basic "+base64.b64encode(b"alice:pw").decode()}
    with tempfile.TemporaryDirectory() as blobs, sync_playwright() as pw:
        os.environ["BLOB_ROOT"] = blobs
        store = client.post("/storage",headers=headers,data={"name":"테스트"}).location.split("/")[-1]
        filename = "東京 자료/매출 集計.csv"
        quoted_filename = '東京 자료/참고  "확인" & 메모.txt'
        assert client.post(f"/storage/{store}/files",headers=headers,data={"file":(BytesIO(b"x"),filename)}).status_code==302
        assert client.post(f"/storage/{store}/files",headers=headers,data={"file":(BytesIO(b"x"),"東京 자료/notes.txt")}).status_code==302
        folder, _, name = quoted_filename.rpartition("/")
        assert client.post(f"/storage/{store}/manage",headers=headers,
            data={"action":"rename","folder":folder,"source":"notes.txt","name":name}).status_code==302
        browser = pw.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH"),args=["--no-sandbox"])
        page = browser.new_page(http_credentials={"username":"alice","password":"pw"}, locale="ko")
        page.goto(host+"/?space="+store)
        assert page.locator("html").get_attribute("lang") == "ko"
        for preference, expected, message in (
            ("ja", "ja", "メッセージ"), ("en", "en", "Message"), ("auto", "ko", "메시지")
        ):
            page.locator("#account-open").click()
            with page.expect_navigation():
                page.locator("#ui-language").select_option(preference)
            assert page.locator("html").get_attribute("lang") == expected
            page.get_by_role("textbox", name=message, exact=True).wait_for()
            assert page.evaluate("window.tpText('Message')") == message
            page.reload()
            assert page.locator("#ui-language").input_value() == preference
        prompt = page.get_by_role("textbox",name="메시지",exact=True)
        assert page.locator("#live-mode").is_hidden()
        def compose_label(label):
            return page.evaluate("label => window.tpText(label)", label)

        upload = page.get_by_role("button", name=compose_label("Upload files"), exact=True)
        upload.focus()
        upload.press("Enter")
        assert page.locator("#chat-upload").is_visible()
        page.keyboard.press("Escape")
        assert upload.evaluate("element => document.activeElement === element")
        for mode in ("plan","review","agent"):
            prompt.fill("/"+mode)
            page.locator("#suggestions [role=option]").filter(has_text="/"+mode).first.click()
            assert prompt.input_value()==""
            assert page.locator("#execution-mode").input_value()==mode
            assert page.locator("#mode-hint").is_visible()==(mode!="agent")
            if mode=="review":
                page.locator("#review-hint input").check()
        assert not page.locator("#review-hint input").is_checked()
        prompt.fill("first line")
        prompt.press("Shift+Enter")
        prompt.type("second line")
        prompt.press("Alt+Enter")
        assert prompt.input_value() == "first line\nsecond line\n"
        prompt.fill("/skills")
        page.locator("#suggestions [role=option]").filter(has_text="/skills").click()
        assert page.locator("#tool-dialog").is_visible()
        page.locator("#cancel-tools").click()
        prompt.fill("/skill-creator")
        page.locator("#suggestions [role=option]").filter(has_text="/skill-creator").wait_for()
        prompt.fill("/skill:skill-creator")
        page.locator("#suggestions [role=option]").filter(has_text="/skill:skill-creator").click()
        assert prompt.input_value() == "/skill:skill-creator "
        prompt.fill("/model fast")
        prompt.press("Enter")
        assert page.locator('[name=model]').input_value()=="fast"
        searches=[]
        page.on("request",lambda req: searches.append(req.url) if "/search?" in req.url else None)
        prompt.evaluate("""e => {
            for (const value of ['@','@매','@매출']) {
                e.value=value;
                e.dispatchEvent(new Event('input',{bubbles:true}));
            }
        }""")
        page.get_by_role("option",name="파일 · "+filename).click()
        assert prompt.input_value()=='@"'+filename+'" '
        assert len(searches)==1
        prompt.fill("/skill:workspace-reports @매출")
        page.get_by_role("option", name="파일 · " + filename).wait_for()
        prompt.press("Enter")
        assert prompt.input_value() == '/skill:workspace-reports @"' + filename + '" '
        reference = '@' + json.dumps(quoted_filename, ensure_ascii=False)
        prompt.fill('@"참고  \\"확인')
        page.get_by_role("option", name="파일 · " + quoted_filename).click()
        assert prompt.input_value() == reference + " "
        prompt.fill("@검토")
        page.get_by_role("option",name="에이전트 · 검토 담당").click()
        assert prompt.input_value()=='@agent:"검토 담당" '
        page.goto(host+f"/storage/{store}?folder=東京%20자료")
        page.get_by_role("link", name=quoted_filename.split("/")[-1]).click()
        with page.expect_navigation():
            page.locator("#discuss-file").click()
        assert prompt.input_value() == reference + " 파일을 분석해 줘."
        path = client.post("/sessions",headers=headers,data={"storage":store}).location
        command_queries=[]
        def command_discovery(route):
            from urllib.parse import parse_qs, urlsplit
            packages = parse_qs(urlsplit(route.request.url).query).get("packages", [])
            command_queries.append(packages)
            if not packages and ["외부"] in command_queries:
                route.fulfill(status=503, json={"message": "temporarily offline"})
                return
            commands = [{"name":"example.chart_v2", "description":"Example", "source":"prompt"}]
            if "외부" in packages:
                commands.append({"name":"external.report", "description":"외부 보고서", "source":"prompt"})
            route.fulfill(json={"commands":commands})
        page.route("**/commands?**", command_discovery)
        page.goto(host+path)
        page.evaluate("""() => {
            const box = document.createElement('input');
            box.type = 'checkbox'; box.name = 'packages'; box.value = '외부';
            box.setAttribute('form', 'compose'); box.id = 'external-package';
            document.body.append(box);
            const unrelated = box.cloneNode(); unrelated.removeAttribute('form');
            unrelated.id = 'unrelated-package'; unrelated.value = 'unrelated'; unrelated.checked = true;
            document.body.append(unrelated);
        }""")
        prompt.fill('/external')
        page.locator('#external-package').check()
        page.wait_for_function("() => window.tpRuntimeCommand('/external.report')")
        prompt.fill('/external')
        page.get_by_role('option', name='/external.report　외부 보고서').wait_for()
        assert command_queries[-1] == ['외부']
        prompt.fill('/external.report @매출')
        page.get_by_role('option', name='파일 · ' + filename).wait_for()
        with page.expect_response(lambda response: "/commands?" in response.url and response.status == 503):
            page.locator('#external-package').uncheck()
        page.wait_for_function("() => !window.tpRuntimeCommand('/external.report')")
        assert command_queries[-1] == []
        prompt.fill('/external')
        assert page.get_by_role('option', name='/external.report　외부 보고서').count() == 0
        command_queries.clear()
        with db() as c:
            c.execute("""INSERT INTO runtime_profile(id,name,cpu_millis,memory_mib,temporary_mib,timeout_seconds)
                         VALUES ('fast-run','Fast run',1000,1024,1024,600)""")
        page.reload()
        page.locator('[name=runtime_profile]').select_option("fast-run")
        page.route("**/runtime-profiles*", lambda route: route.abort())
        prompt.fill("/reasoning high")
        with page.expect_navigation():
            page.get_by_role("button", name=compose_label("Send"), exact=True).click()
        assert page.locator('[name=reasoning_effort]').input_value()=="high"
        assert page.locator('[name=runtime_profile]').input_value()=="fast-run"
        page.unroute("**/runtime-profiles*")
        with db() as c:
            assert c.execute("SELECT count(*) AS n FROM analysis_run WHERE session_id=%s",(path.split("/")[-1],)).fetchone()["n"]==0
        sent=[]
        def live_input(route):
            sent.append(route.request.post_data_json)
            route.fulfill(status=500 if len(sent)==1 else 202,json={"status":"pending"})
        page.route("**/runs/*/input",live_input)
        page.evaluate("""() => {
          const turn=document.createElement('div');
          turn.className='turn'; turn.id='run-123'; turn.dataset.state='running'; turn.dataset.liveReady='1';
          turn.innerHTML=`<form class="live-ui" data-run="123" data-ui-id="confirm-1" data-method="confirm"><input type="radio" name="value" value="true" checked><button>Answer</button><small role="status"></small></form>`;
          document.querySelector('#turns').append(turn);
          updateWorkStatus();
        }""")
        delivery = page.get_by_role("combobox", name=compose_label("Message delivery"))
        assert delivery.is_visible()
        live_hint = page.locator("#live-hint")
        assert live_hint.is_visible()
        steering_hint = live_hint.inner_text()
        dock = page.locator(".composer-dock")
        dock.evaluate("element => element.style.maxWidth = '320px'")
        assert page.locator("#compose").evaluate("element => element.scrollWidth <= element.clientWidth")
        assert upload.is_visible()
        assert delivery.is_visible()
        dock.evaluate("element => element.style.removeProperty('max-width')")
        page.set_viewport_size({"width": 390, "height": 844})
        assert page.locator("#compose").evaluate("element => element.scrollWidth <= element.clientWidth")
        assert upload.is_visible()
        send = page.get_by_role("button", name=compose_label("Send"), exact=True)
        prompt.fill("hello live")
        send.click()
        page.wait_for_function("() => document.querySelector('#live-send-status').textContent.includes('다시')")
        assert prompt.input_value()=="hello live"
        send.click()
        page.wait_for_function("() => document.querySelector('[name=prompt]').value === ''")
        assert sent[0]["kind"]=="steer" and sent[0]["text"]=="hello live"
        assert sent[0]["key"]==sent[1]["key"]
        page.evaluate("""id => {
            const item = document.createElement('p');
            item.className='live-input-status';
            item.dataset.liveId=id;
            item.dataset.delivery='accepted';
            document.querySelector('#run-123').append(item);
            updateWorkStatus();
        }""",sent[1]["key"])
        assert page.locator("#live-send-status").inner_text() == page.evaluate("tpText('Accepted')")
        delivery.select_option("follow_up")
        assert steering_hint and live_hint.inner_text() != steering_hint
        prompt.fill("follow up")
        send.click()
        page.wait_for_function("() => document.querySelector('[name=prompt]').value === ''")
        assert sent[2]["kind"]=="follow_up"
        page.locator(".live-ui button").click()
        page.wait_for_function("() => !document.querySelector('.live-ui')")
        assert sent[3]["kind"]=="ui" and sent[3]["value"] is True
        prompt.fill("/exa")
        page.get_by_role("option",name="/example.chart_v2　Example").wait_for()
        prompt.fill("/example.chart_v2 this month")
        assert page.locator("#suggestions").is_hidden()
        prompt.press("Enter")
        page.wait_for_function("() => document.querySelector('[name=prompt]').value === ''")
        assert sent[4]["text"] == "/example.chart_v2 this month" and sent[4]["kind"] == "follow_up"
        delivery.focus()
        page.locator("#run-123").evaluate("element => { element.remove(); updateWorkStatus(); }")
        assert delivery.is_hidden() and live_hint.is_hidden()
        assert prompt.evaluate("element => document.activeElement === element")
        prompt.fill("")
        page.emulate_media(color_scheme="dark")
        page.locator("#account-open").click()
        page.locator("#theme").select_option("system")
        dark=page.evaluate("getComputedStyle(document.body).backgroundColor")
        page.locator("#theme").select_option("light")
        assert page.evaluate("getComputedStyle(document.body).backgroundColor") != dark
        page.reload()
        assert page.locator("#theme").input_value()=="light"
        page.set_viewport_size({"width":390,"height":844})
        toggle=page.locator("#nav-toggle")
        toggle.click()
        assert page.locator("#mobile-navigation .history").is_visible()
        page.keyboard.press("Escape")
        assert toggle.evaluate("e=>document.activeElement===e")
        toggle.click()
        page.get_by_role("link",name="워크스페이스",exact=True).click()
        page.get_by_role("heading",name="워크스페이스",exact=True).wait_for()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        browser.close()
    print("Chromium model selection, saved reasoning, Unicode file and agent mentions passed.")


if __name__=="__main__":
    main()

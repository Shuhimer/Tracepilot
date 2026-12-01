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
            with page.expect_navigation():
                page.locator("#ui-language").select_option(preference)
            assert page.locator("html").get_attribute("lang") == expected
            page.get_by_role("textbox", name=message, exact=True).wait_for()
            assert page.evaluate("window.tpText('Message')") == message
            page.reload()
            assert page.locator("#ui-language").input_value() == preference
        prompt = page.get_by_role("textbox",name="메시지",exact=True)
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
        page.get_by_role("link", name="📄 " + quoted_filename.split("/")[-1]).click()
        with page.expect_navigation():
            page.locator("#discuss-file").click()
        assert prompt.input_value() == reference + " 파일을 분석해 줘."
        path = client.post("/sessions",headers=headers,data={"storage":store}).location
        page.goto(host+path)
        prompt.fill("/reasoning high")
        with page.expect_navigation():
            page.get_by_role("button",name="전송 ↑").click()
        assert page.locator('[name=reasoning_effort]').input_value()=="high"
        with db() as c:
            assert c.execute("SELECT count(*) AS n FROM analysis_run WHERE session_id=%s",(path.split("/")[-1],)).fetchone()["n"]==0
        page.emulate_media(color_scheme="dark")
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
        page.get_by_role("link",name="내 파일",exact=True).click()
        page.get_by_role("heading",name="내 파일",exact=True).wait_for()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        browser.close()
    print("Chromium model selection, saved reasoning, Unicode file and agent mentions passed.")


if __name__=="__main__":
    main()

"""Workspace selection and real Chromium downloads on a dedicated migrated PostgreSQL DB."""
import os
from io import BytesIO
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from playwright.sync_api import expect, sync_playwright
from smoke import app, serve


def archive(page, button, expected):
    with page.expect_download() as event:
        button.click()
    download = event.value
    assert download.suggested_filename.endswith(".zip")
    with ZipFile(download.path()) as bundle:
        names = [item.filename for item in bundle.infolist() if not item.is_dir()]
        assert sorted(names) == sorted(expected), names
        for name, content in expected.items():
            assert bundle.read(name) == content


def main():
    host = serve(app)
    os.environ["PUBLIC_ORIGIN"] = host
    client = app.test_client()

    def post(path, **data):
        response = client.post(path, auth=("alice", "pw"), headers={"Origin": host}, data=data)
        assert response.status_code == 302, response.status_code
        return response.location

    folder = "분기 자료"
    nested = {folder + "/2026/매출 내역.csv": b"month,sales\n1,120\n"}
    files = {"a.txt": b"first", "b.txt": b"middle", "c.txt": b"last"}
    with TemporaryDirectory() as root, sync_playwright() as pw:
        os.environ["BLOB_ROOT"] = root
        workspace = post("/storage", name="Downloads")
        for path, content in {**files, **nested}.items():
            post(workspace + "/files", file=(BytesIO(content), path))
        post(workspace + "/sharing", member="bob", role="viewer")
        browser = pw.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH"), args=["--no-sandbox"])
        page = browser.new_page(http_credentials={"username": "alice", "password": "pw"})
        page.goto(host + workspace)
        selected = page.locator('tr[data-open][aria-selected="true"]')
        download = page.locator("#download")
        expect(download).to_be_disabled()
        first = page.locator('tr[data-name="a.txt"] a')
        last = page.locator('tr[data-name="c.txt"] a')
        first.click()
        with page.expect_download() as event:
            download.click()
        assert event.value.suggested_filename == "a.txt"
        assert event.value.path().read_bytes() == files["a.txt"]

        last.click(modifiers=["Control"])
        expect(selected).to_have_count(2)
        expect(page.locator("#delete")).to_be_disabled()
        first.click(button="right")
        expect(selected).to_have_count(2)
        archive(page, page.locator('#context-menu [data-action="download"]'),
                {key: files[key] for key in ("a.txt", "c.txt")})

        first.click()
        last.click(modifiers=["Shift"])
        expect(selected).to_have_count(3)
        archive(page, download, files)
        first.click()
        page.keyboard.press("Control+a")
        expect(selected).to_have_count(4)
        expect(page.locator("#select-all")).to_be_checked()
        archive(page, download, {**files, **nested})
        page.locator("#select-all").uncheck()
        expect(download).to_be_disabled()

        viewer = browser.new_page(http_credentials={"username": "bob", "password": "pw"},
                                  viewport={"width": 390, "height": 844}, locale="ko-KR")
        viewer.goto(host + workspace)
        expect(viewer.locator("#delete, #rename, #cut")).to_have_count(0)
        viewer.locator(f'tr[data-name="{folder}"] input.file-select').check()
        archive(viewer, viewer.locator("#download"), nested)
        viewer.locator('tr[data-name="a.txt"] input.file-select').check()
        archive(viewer, viewer.locator("#download"), {**nested, "a.txt": files["a.txt"]})
        assert viewer.evaluate("document.documentElement.scrollWidth <= innerWidth")
        browser.close()
    print("Workspace downloads, keyboard ranges, context selection and mobile viewer passed.")


if __name__ == "__main__":
    main()

"""Uploads in Chromium and downloads while the web server is stopped and replaced in the middle."""
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import time

from playwright.sync_api import expect, sync_playwright
import requests

from smoke import app, db

SIZE = 60 * 1024 ** 2


class Proxy:
    """Forwards slowly to the current server and, like an Ingress, keeps its address while servers change."""

    def __init__(self):
        self.port, self.rate = None, 40 * 1024 ** 2
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.address = "http://127.0.0.1:%s" % self.listener.getsockname()[1]
        threading.Thread(target=self.accept, daemon=True).start()

    def accept(self):
        while True:
            near, _ = self.listener.accept()
            try:
                far = socket.create_connection(("127.0.0.1", self.port))
            except OSError:
                near.close()
                continue
            threading.Thread(target=self.serve, args=(near, far), daemon=True).start()

    def serve(self, near, far):
        # Close both ends when one is gone. Otherwise the browser waits to send the rest of its request.
        with near, far:
            back = threading.Thread(target=self.copy, args=(far, near), daemon=True)
            back.start()
            self.copy(near, far)
            back.join()

    def copy(self, source, target):
        try:
            while data := source.recv(65536):
                time.sleep(len(data) / self.rate)
                target.sendall(data)
        except OSError:
            pass
        for link in (source, target):
            try:
                link.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


def start(proxy):
    """The production server, with a separate process group so it can stop at once."""
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    process = subprocess.Popen([sys.executable, "-m", "gunicorn", "--bind", f"127.0.0.1:{port}", "--workers", "1", "--threads", "8",
                                "--no-control-socket", "--log-level", "error", "service.app:app"], start_new_session=True)
    for _ in range(100):
        try:
            if requests.get(f"http://127.0.0.1:{port}/health", timeout=2).ok:
                break
        except requests.ConnectionError:
            time.sleep(.1)
    proxy.port = port
    return process


def stop(process):
    os.killpg(process.pid, signal.SIGKILL)
    process.wait()


def received():
    with db() as c:
        row = c.execute("SELECT received FROM file_upload ORDER BY updated_at DESC LIMIT 1").fetchone()
        return row["received"] if row else 0


def wait_for_part(page, above=0):
    for _ in range(200):
        if (value := received()) > above:
            return value
        page.wait_for_timeout(50)
    raise AssertionError("No part arrived")


def main():
    proxy = Proxy()
    os.environ["PUBLIC_ORIGIN"] = proxy.address
    content = os.urandom(SIZE)
    with TemporaryDirectory() as root, sync_playwright() as pw:
        os.environ["BLOB_ROOT"] = str(Path(root) / "blobs")
        source = Path(root) / "big.bin"
        source.write_bytes(content)
        (Path(root) / "small.txt").write_text("small")
        workspace = app.test_client().post("/storage", auth=("alice", "pw"), headers={"Origin": proxy.address}, data={"name": "Transfers"}).location
        server = start(proxy)
        browser = pw.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH"), args=["--no-sandbox"])
        page = browser.new_page(http_credentials={"username": "alice", "password": "pw"})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        try:
            page.goto(proxy.address + workspace)
            choose = page.locator(".upload-box input[name=file]")
            message = page.locator(".upload-box [role=status]")

            # The server disappears during the upload. The page waits and continues on the next one.
            choose.set_input_files([source, Path(root) / "small.txt"])
            page.locator(".upload-box [type=submit]").click()
            wait_for_part(page)
            expect(page.locator(".upload-box progress")).to_be_visible()
            stop(server)
            expect(message).to_contain_text("Received data is kept")
            before = received()
            assert 0 < before < SIZE
            server = start(proxy)
            wait_for_part(page, before)
            # The page is reloaded. Choosing the same file continues as well.
            page.reload()
            before = received()
            assert before < SIZE
            starts = []
            page.on("response", lambda response: response.url.endswith("/uploads") and starts.append(response.json()["received"]))
            choose.set_input_files([source, Path(root) / "small.txt"])
            page.locator(".upload-box [type=submit]").click()
            expect(page.locator('tr[data-name="big.bin"]')).to_be_visible(timeout=30000)
            expect(page.locator('tr[data-name="small.txt"]')).to_be_visible()
            assert starts and starts[0] >= before, (starts, before)

            # A download that ends early continues on the next server with the same version of the file.
            session = requests.Session()
            session.auth = ("alice", "pw")
            url, received_data = proxy.address + workspace + "/download?path=big.bin", bytearray()
            with session.get(url, stream=True, timeout=10) as first:
                tag = first.headers["ETag"]
                assert first.raw.version == 11 and first.headers["Accept-Ranges"] == "bytes"
                try:
                    for part in first.iter_content(1024 ** 2):
                        received_data += part
                        if server and len(received_data) > SIZE // 4:
                            stop(server)
                            server = None
                except requests.RequestException:
                    pass
            assert 0 < len(received_data) < SIZE
            server = start(proxy)
            rest = session.get(url, headers={"Range": f"bytes={len(received_data)}-", "If-Range": tag}, timeout=30)
            assert rest.status_code == 206 and received_data + rest.content == content
            with page.expect_download() as event:
                page.locator('tr[data-name="big.bin"] a').click()
                page.locator("#download").click()
            assert event.value.path().read_bytes() == content
            assert not errors, errors
        finally:
            browser.close()
            if server:
                stop(server)
    print("Uploads and downloads continued after the web server was replaced.")


if __name__ == "__main__":
    main()

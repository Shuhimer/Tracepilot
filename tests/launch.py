"""Exercise installer verification against the public endpoint contract."""
from contextlib import redirect_stdout
from io import BytesIO, StringIO
import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs

from scripts import launch


ORIGIN = "https://verification.example"
STORE = "/storage/ce39d064-daa3-4aa7-a586-479066885b9c"


class Response(BytesIO):
    status = 200


class PublicEndpoints:
    def __init__(self, case, states, report):
        self.case = case
        self.states = iter(states)
        self.report = report
        self.paths = []
        self.name = self.key = self.upload = None

    def redirect(self, req, path):
        raise HTTPError(req.full_url, 302, "Found", {"Location": path}, BytesIO())

    def open(self, req, timeout):
        self.case.assertEqual(req.get_header("Authorization"), "Basic YWxpY2U6cHc=")
        self.case.assertEqual(req.get_header("Origin"), ORIGIN)
        self.case.assertTrue(0 < timeout <= 30)
        path = req.selector
        self.paths.append(path)
        if path == "/health":
            return Response(b"ok")
        if path == "/storage":
            self.name = parse_qs(req.data.decode())["name"][0]
            self.redirect(req, STORE)
        if path == STORE + "/files":
            self.upload = req.data
            self.redirect(req, STORE + "?folder=")
        if path == STORE + "/download?path=sales.csv":
            return Response((launch.SALES_FIXTURE / "sales.csv").read_bytes())
        if path == "/sessions":
            form = parse_qs(req.data.decode())
            self.case.assertEqual(form["storage"], [STORE.removeprefix("/storage/")])
            self.case.assertIn("python3 analyze.py", form["prompt"][0])
            self.key = form["key"][0]
            self.redirect(req, "/sessions/" + self.key)
        if path == f"/sessions/{self.key}?fragment=1":
            state = next(self.states)
            return Response((f'<div class="turn" data-request-key="other" data-state="succeeded"></div>'
                             f'<div data-state="{state}" data-request-key="{self.key}" class="turn"></div>').encode())
        if path == STORE + "/download?path=report.json":
            return Response(json.dumps(self.report).encode())
        if path == STORE + "/delete":
            self.case.assertEqual(parse_qs(req.data.decode()), {"confirm_name": [self.name]})
            self.redirect(req, "/?view=files")
        self.case.fail(f"Unexpected request to {path}")


class InstallerVerification(unittest.TestCase):
    def setUp(self):
        self.output = self.enterContext(redirect_stdout(StringIO()))
        self.enterContext(patch("builtins.input", return_value="alice"))
        self.enterContext(patch.object(launch.getpass, "getpass", return_value="pw"))
        self.enterContext(patch.object(launch.time, "sleep"))

    def verify(self, endpoints, timeout=None):
        with patch.object(launch, "build_opener", return_value=endpoints):
            launch.verify({"env": {"PUBLIC_ORIGIN": ORIGIN}}, run_timeout=timeout)

    def test_basic_verification_only_round_trips_csv(self):
        endpoints = PublicEndpoints(self, [], None)
        self.verify(endpoints)
        self.assertEqual(endpoints.paths, ["/health", "/storage", STORE + "/files", STORE + "/download?path=sales.csv"])
        self.assertIn(b'filename="sales.csv"', endpoints.upload)
        self.assertNotIn(b'filename="analyze.py"', endpoints.upload)

    def test_analysis_polls_its_own_turn_and_removes_the_fixture(self):
        endpoints = PublicEndpoints(self, ["queued", "running", "succeeded"], {
            "rows": [["2026-01", 1200000, None], ["2026-02", 1450000, 250000], ["2026-03", 1650000, 200000]],
        })
        self.verify(endpoints, 5)
        self.assertIn(b'filename="analyze.py"', endpoints.upload)
        self.assertEqual(endpoints.paths[-5:], [f"/sessions/{endpoints.key}?fragment=1"] * 3 +
                         [STORE + "/download?path=report.json", STORE + "/delete"])

    def test_failed_turn_or_bad_report_leaves_the_fixture(self):
        for state, message in (("failed", "analysis failed"), ("succeeded", "expected monthly totals")):
            with self.subTest(state=state):
                endpoints = PublicEndpoints(self, [state], {"rows": [["2026-01", 1]]})
                with self.assertRaisesRegex(ValueError, message):
                    self.verify(endpoints, 5)
                self.assertNotIn(STORE + "/delete", endpoints.paths)
                self.assertIn(ORIGIN + STORE, self.output.getvalue())

    def test_timeout_stops_polling_and_leaves_the_fixture(self):
        endpoints = PublicEndpoints(self, ["running"], None)
        with patch.object(launch.time, "monotonic", side_effect=[100, 100, 101, 101]):
            with self.assertRaisesRegex(ValueError, "timed out after 1s.*running"):
                self.verify(endpoints, 1)
        self.assertEqual(endpoints.paths[-1], f"/sessions/{endpoints.key}?fragment=1")


if __name__ == "__main__":
    unittest.main()

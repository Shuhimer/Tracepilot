"""Exercise installer verification against the public endpoint contract."""
from contextlib import redirect_stdout
from io import BytesIO, StringIO
import json
import re
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs

import yaml

from scripts import launch


ORIGIN = "https://verification.example"
STORE = "/storage/ce39d064-daa3-4aa7-a586-479066885b9c"


class Response(BytesIO):
    status = 200


class PublicEndpoints:
    def __init__(self, case, states, report, auth="Basic YWxpY2U6cHc=", cookie=None):
        self.case = case
        self.auth = auth
        self.cookie = cookie
        self.states = iter(states)
        self.report = report
        self.paths = []
        self.name = self.key = self.upload = None

    def redirect(self, req, path):
        raise HTTPError(req.full_url, 302, "Found", {"Location": path}, BytesIO())

    def open(self, req, timeout):
        self.case.assertEqual(req.get_header("Authorization"), self.auth)
        self.case.assertEqual(req.get_header("Cookie"), self.cookie)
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
        self.enterContext(patch.dict(launch.os.environ, {"TRACEPILOT_VERIFY_COOKIE": "", "TRACEPILOT_VERIFY_BEARER": ""}))

    def verify(self, endpoints, timeout=None):
        with patch.object(launch, "build_opener", return_value=endpoints):
            launch.verify({"env": {"PUBLIC_ORIGIN": ORIGIN}}, run_timeout=timeout)

    def test_basic_verification_only_round_trips_csv(self):
        endpoints = PublicEndpoints(self, [], None)
        self.verify(endpoints)
        self.assertEqual(endpoints.paths, ["/health", "/storage", STORE + "/files", STORE + "/download?path=sales.csv"])
        self.assertIn(b'filename="sales.csv"', endpoints.upload)
        self.assertNotIn(b'filename="analyze.py"', endpoints.upload)

    def test_external_cookie_and_bearer_verification(self):
        for key, value, auth, cookie in (("TRACEPILOT_VERIFY_COOKIE", "session=secret", None, "session=secret"),
                                         ("TRACEPILOT_VERIFY_BEARER", "secret", "Bearer secret", None)):
            with self.subTest(key=key), patch.dict(launch.os.environ, {key: value}):
                self.verify(PublicEndpoints(self, [], None, auth, cookie))

    def test_rejects_ambiguous_or_multiline_credentials(self):
        for values in ({"TRACEPILOT_VERIFY_COOKIE": "x", "TRACEPILOT_VERIFY_BEARER": "y"},
                       {"TRACEPILOT_VERIFY_COOKIE": "x\nInjected: y"}):
            with self.subTest(values=values), patch.dict(launch.os.environ, values):
                with self.assertRaises(ValueError):
                    self.verify(PublicEndpoints(self, [], None))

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


class PublicRoutes(unittest.TestCase):
    def test_ingress_publishes_every_browser_route(self):
        env = {"USERS_JSON": "{}", "WORKER_SECRET": "x" * 32, "PUBLIC_ORIGIN": ORIGIN, "TRACEPILOT_INTEGRATION_API": "true"}
        with patch.dict("os.environ", env):
            from service.app import app
        rules = launch.ingress({"env": env, "ingress_class": "nginx", "tls_secret": "tls"})["spec"]["rules"]
        prefixes = [entry["path"] for entry in rules[0]["http"]["paths"] if entry["path"] != "/"]
        for rule in app.url_map.iter_rules():
            if rule.rule != "/" and not rule.rule.startswith("/internal/"):
                self.assertTrue(any((rule.rule + "/").startswith(prefix + "/") for prefix in prefixes), rule.rule)


class InstallerConfiguration(unittest.TestCase):
    def config(self):
        config = json.loads(launch.TEMPLATE.read_text())
        config.update(context="cluster", web_image="private/web:latest", ingress_class="nginx", tls_secret="tls")
        config["env"].update(DATABASE_URL="postgres://db/test", PUBLIC_ORIGIN=ORIGIN, MODEL_URL="https://model.example",
                             MODEL_KEY="key", MODEL_ID="model", S3_ENDPOINT="https://s3.example", S3_BUCKET="bucket",
                             AWS_ACCESS_KEY_ID="key", AWS_SECRET_ACCESS_KEY="secret", RUNTIME_CLASS="sandbox",
                             WORKER_IMAGE="worker:latest", WORKER_SECRET="x" * 32,
                             USERS_JSON='{"alice":"hash"}', ADMIN_USERS_JSON='["alice"]')
        return config

    def test_runtime_registry_catalog(self):
        config = self.config()
        config["env"]["RUNTIME_REGISTRIES_JSON"] = '{"pip":{"data":"pip-data"},"npm":{"js":"npm-ui.v2"}}'
        launch.validate(config)
        for invalid in ("{", "[]", '{"apt":{}}', '{"pip":[]}', '{"pip":{"data":"a","data":"b"}}',
                        '{"pip":{"":"a"}}', '{"npm":{"js":"https://example"}}', '{"pip":{"py":"bad..map"}}'):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "RUNTIME_REGISTRIES_JSON"):
                config["env"]["RUNTIME_REGISTRIES_JSON"] = invalid
                launch.validate(config)

    def test_init_external_provider_needs_no_basic_credentials(self):
        with tempfile.TemporaryDirectory() as tmp, patch("builtins.input", side_effect=["private.identity:create", "private.directory:create", "operator"]), patch.object(launch.getpass, "getpass") as password:
            path = Path(tmp) / "config.json"
            with redirect_stdout(StringIO()):
                launch.initial_config(path)
            config = json.loads(path.read_text())
            self.assertEqual(config["env"]["TRACEPILOT_IDENTITY_PROVIDER"], "private.identity:create")
            self.assertNotIn("USERS_JSON", config["env"])
            self.assertEqual(json.loads(config["env"]["ADMIN_USERS_JSON"]), ["operator"])
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            password.assert_not_called()

    def test_external_providers_do_not_require_basic_users(self):
        config = self.config()
        config["env"].update(TRACEPILOT_IDENTITY_PROVIDER="private.identity:create",
                             TRACEPILOT_DIRECTORY_PROVIDER="private.directory:create")
        del config["env"]["USERS_JSON"], config["env"]["ADMIN_USERS_JSON"]
        launch.validate(config)
        for invalid in ("", "bad reference"):
            config["env"]["TRACEPILOT_DIRECTORY_PROVIDER"] = invalid
            with self.assertRaisesRegex(ValueError, "module:factory"):
                launch.validate(config)

    def test_external_users_and_admins_are_validated(self):
        config = self.config()
        config["env"]["TRACEPILOT_IDENTITY_PROVIDER"] = "private.identity:create"
        for key, value in (("USERS_JSON", '[]'), ("USERS_JSON", '{"user": 42}'),
                           ("ADMIN_USERS_JSON", '[42]'), ("ADMIN_USERS_JSON", '[" bad "]')):
            with self.subTest(key=key, value=value):
                modified = json.loads(json.dumps(config))
                modified["env"][key] = value
                with self.assertRaises(ValueError):
                    launch.validate(modified)

    def test_database_secret_validation(self):
        config = self.config()
        for reference in ({}, {"name": "Bad Name", "key": "url"}, {"name": "db", "key": "bad/key"},
                          {"name": "analysis-config", "key": "DATABASE_URL"}):
            with self.subTest(reference=reference):
                modified = json.loads(json.dumps(config))
                modified["database_secret"] = reference
                modified["env"].pop("DATABASE_URL")
                with self.assertRaises(ValueError):
                    launch.validate(modified)
        config["database_secret"] = {"name": "db", "key": "url"}
        with self.assertRaisesRegex(ValueError, "either"):
            launch.validate(config)
        del config["env"]["DATABASE_URL"]
        launch.validate(config)
        del config["database_secret"]
        with self.assertRaisesRegex(ValueError, "DATABASE_URL"):
            launch.validate(config)

    def test_deployment_renders_database_reference_for_all_consumers(self):
        revisions = []
        for external in (False, True, "rotated"):
            config = self.config()
            if external:
                config["database_secret"] = {"name": "database-credentials", "key": "connection2" if external == "rotated" else "connection"}
                del config["env"]["DATABASE_URL"]
            launch.validate(config)
            with self.subTest(external=external), patch.object(launch.subprocess, "run") as run, redirect_stdout(StringIO()):
                run.return_value.returncode = 0
                run.return_value.stdout = '{"major": "1", "minor": "28+"}'
                with self.assertRaisesRegex(ValueError, "1.29"):
                    launch.launch("deploy", config)
                self.assertFalse(any("apply" in call.args[0] for call in run.call_args_list))
                run.return_value.stdout = '{"major": "1", "minor": "29+"}'
                launch.launch("deploy", config)
                applications = [call.kwargs["input"] for call in run.call_args_list if "input" in call.kwargs]
                secret = json.loads(applications[0])
                self.assertEqual("DATABASE_URL" in secret["data"], not external)
                ref = ('{name: "database-credentials", key: "connection2"}' if external == "rotated" else
                       '{name: "database-credentials", key: "connection"}' if external else
                       '{name: "analysis-config", key: "DATABASE_URL"}')
                self.assertEqual(applications[1].count(ref), 3)
                self.assertEqual(applications[1].count("tracepilot-config:"), 2)
                revisions.append(re.search(r'tracepilot-config: "([a-f0-9]+)"', applications[1]).group(1))
        self.assertNotEqual(revisions[0], revisions[1])
        self.assertNotEqual(revisions[1], revisions[2])

    def test_basic_user_validation_and_public_ingress(self):
        config = self.config()
        launch.validate(config)
        config["env"]["USERS_JSON"] = "{}"
        with self.assertRaisesRegex(ValueError, "user and administrator"):
            launch.validate(config)
        paths = {p["path"] for p in launch.ingress(config)["spec"]["rules"][0]["http"]["paths"]}
        self.assertTrue({"/auth", "/directory", "/runtime-profiles"} <= paths)
        self.assertNotIn("/internal", paths)
        self.assertTrue({"/jobs", "/notifications", "/schedules"} <= paths)
        self.assertNotIn("/api/v1", paths)
        config["env"]["TRACEPILOT_INTEGRATION_API"] = "true"
        self.assertIn("/api/v1", {p["path"] for p in launch.ingress(config)["spec"]["rules"][0]["http"]["paths"]})


    def test_stream_server(self):
        config = self.config()
        for value in (-1, 1001, True, "300"):
            config["event_streams"] = value
            with self.assertRaisesRegex(ValueError, "event_streams"):
                launch.validate(config)
        config["event_streams"] = 500
        with self.assertRaisesRegex(ValueError, "requires"):
            launch.validate(config)
        config["env"].update(TRACEPILOT_INTEGRATION_API="true", TRACEPILOT_PERSONAL_TOKENS="true")
        config["database_secret"] = {"name": "database", "key": "url"}
        del config["env"]["DATABASE_URL"]
        launch.validate(config)
        paths = {p["path"]: p["backend"]["service"]["name"] for p in launch.ingress(config)["spec"]["rules"][0]["http"]["paths"]}
        self.assertEqual((paths["/api/v1/streams"], paths["/api/v1"]), ("streams", "web"))
        text = launch.service_manifests(config)
        self.assertNotIn("key: DATABASE_URL", text)
        documents = [d for d in yaml.safe_load_all(text) if d]
        pod, = [d["spec"]["template"] for d in documents if d["kind"] == "Deployment" and d["metadata"]["name"] == "streams"]
        self.assertIn("tracepilot-config", pod["metadata"]["annotations"])
        # Run pods may reach only the web service.
        self.assertNotEqual(pod["metadata"]["labels"]["app"], "analysis-web")
        container, = pod["spec"]["containers"]
        self.assertEqual(container["image"], config["web_image"])
        self.assertIn({"name": "TRACEPILOT_API_STREAMS", "value": "500"}, container["env"])
        wait = int(container["lifecycle"]["preStop"]["exec"]["command"][1])
        graceful = int(re.search(r"^graceful_timeout = (\d+)$", Path("service/stream_server.py").read_text(), re.M)[1])
        self.assertGreater(pod["spec"]["terminationGracePeriodSeconds"], wait + graceful)
        del config["event_streams"]
        self.assertNotIn("streams", launch.service_manifests(config))
        self.assertNotIn("/api/v1/streams", {p["path"] for p in launch.ingress(config)["spec"]["rules"][0]["http"]["paths"]})

    def test_git_connections(self):
        config = self.config()
        config["git_connections"] = "true"
        with self.assertRaisesRegex(ValueError, "git_connections"):
            launch.validate(config)
        config["git_connections"] = True
        for secret in (None, "short"):
            config["git_key_secret"] = secret
            with self.assertRaisesRegex(ValueError, "git_key_secret"):
                launch.validate(config)
        config["git_key_secret"] = secret = "s" * 64
        launch.validate(config)
        # Only the Git process may hold the secret that opens the keys.
        config["env"]["TRACEPILOT_GIT_KEY_SECRET"] = secret
        with self.assertRaisesRegex(ValueError, "top level"):
            launch.validate(config)
        del config["env"]["TRACEPILOT_GIT_KEY_SECRET"]
        self.assertNotIn(secret, json.dumps(launch.service_env(config)))
        self.assertEqual(launch.service_env(config)["TRACEPILOT_GIT_CONNECTIONS"], "true")
        config["github_app"] = {"id": 1, "key_file": "/missing.pem"}
        with self.assertRaisesRegex(ValueError, "github_app"):
            launch.validate(config)
        with tempfile.NamedTemporaryFile("w", suffix=".pem") as key:
            key.write("APP KEY")
            key.flush()
            config["github_app"]["key_file"] = key.name
            self.assertEqual(launch.git_options(config), {"TRACEPILOT_GIT_KEY_SECRET": secret, "TRACEPILOT_GITHUB_APP_ID": "1", "GITHUB_APP_KEY": "APP KEY"})
        del config["github_app"]
        text = launch.service_manifests(config)
        self.assertNotIn(secret, text)
        pods = {d["metadata"]["name"]: d["spec"]["template"] for d in yaml.safe_load_all(text) if d and d["kind"] == "Deployment"}
        holders = [name for name, pod in pods.items() if "TRACEPILOT_GIT_KEY_SECRET" in json.dumps(pod) or '"name": "git-connections", "key"' in json.dumps(pod)]
        self.assertEqual(holders, ["git-connections"])
        self.assertIn("tracepilot-config", pods["git-connections"]["metadata"]["annotations"])
        self.assertNotEqual(pods["git-connections"]["metadata"]["labels"]["app"], "analysis-web")
        config["git_connections"] = False
        self.assertNotIn("git-connections", launch.service_manifests(config))

    def test_service_manifests(self):
        config = self.config()
        for replicas, budgets in ((None, 0), (3, 1)):
            if replicas:
                config["web_replicas"] = replicas
            documents = [d for d in yaml.safe_load_all(launch.service_manifests(config)) if d]
            deployments = {d["metadata"]["name"]: d["spec"] for d in documents if d["kind"] == "Deployment"}
            self.assertEqual(deployments["web"]["replicas"], replicas or 1)
            self.assertEqual(deployments["controller"]["replicas"], 1)
            self.assertEqual(sum(d["kind"] == "PodDisruptionBudget" for d in documents), budgets)
        for name, spec in deployments.items():
            pod = spec["template"]["spec"]
            self.assertIn("tracepilot-config", spec["template"]["metadata"]["annotations"])
            for container in pod["containers"]:
                self.assertIn("livenessProbe", container)
                self.assertIn("memory", container["resources"]["limits"])
                self.assertEqual(container["image"], config["web_image"])
        # Requests can finish: preStop and the server's own limit fit in the grace period.
        pod = deployments["web"]["template"]["spec"]
        graceful = int(re.search(r'"--graceful-timeout","(\d+)"', Path("Dockerfile").read_text())[1])
        pause = int(pod["containers"][0]["lifecycle"]["preStop"]["exec"]["command"][1])
        self.assertLess(graceful + pause, pod["terminationGracePeriodSeconds"])
        for invalid in (0, 21, "2", True, 1.5):
            config["web_replicas"] = invalid
            with self.assertRaises(ValueError):
                launch.validate(config)
        for path in Path("deploy").glob("*.yaml"):
            list(yaml.safe_load_all(path.read_text()))


if __name__ == "__main__":
    unittest.main()

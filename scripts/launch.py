"""Prepare and deploy TracePilot from a GitHub checkout or source archive."""
import argparse
import base64
import getpass
import hashlib
from html.parser import HTMLParser
import json
import os
import re
from pathlib import Path
import secrets
import subprocess
import sys
import time
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from urllib.error import HTTPError
from uuid import UUID, uuid4

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy"
TEMPLATE = DEPLOY / "minio.example.json"
SALES_FIXTURE = ROOT / "examples/sales"
SALES_TOTALS = [["2026-01", 1200000], ["2026-02", 1450000], ["2026-03", 1650000]]


def initial_config(path):
    user = input("Initial administrator ID: ").strip()
    password = getpass.getpass("Administrator password: ")
    if not user or not password or password != getpass.getpass("Confirm password: "):
        raise ValueError("Administrator ID and matching passwords are required.")
    salt = secrets.token_hex(16)
    digest = hashlib.scrypt(password.encode(), salt=salt.encode(), n=32768, r=8, p=1, maxmem=64 << 20)
    config = json.loads(TEMPLATE.read_text())
    config["env"].update(USERS_JSON=json.dumps({user: f"scrypt:32768:8:1${salt}${digest.hex()}"}),
                         ADMIN_USERS_JSON=json.dumps([user]), WORKER_SECRET=secrets.token_hex(32))
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as handle:
        json.dump(config, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    print(f"{path} created. Fill in the empty settings.")


def validate(config):
    required = json.loads(TEMPLATE.read_text())
    env = config["env"]
    for key in required:
        if key not in ("env", "pi_version") and not str(config.get(key, "")).strip():
            raise ValueError(f"{key} is required.")
    pi_version = config.get("pi_version", "")
    if not isinstance(pi_version, str) or (pi_version not in ("", "latest") and not re.fullmatch(r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?", pi_version)):
        raise ValueError("pi_version must be latest or an exact npm version (for example, 1.7.0).")
    for key in required["env"]:
        if not isinstance(env.get(key), str) or not env[key].strip():
            raise ValueError(f"env.{key} is required.")
    origin = urlsplit(env["PUBLIC_ORIGIN"])
    if origin.scheme != "https" or not origin.hostname or origin.username or origin.password or origin.path or origin.query or origin.fragment:
        raise ValueError("PUBLIC_ORIGIN must be an HTTPS origin without a path.")
    for key, schemes in (("DATABASE_URL", ("postgres", "postgresql")), ("MODEL_URL", ("http", "https")),
                         ("S3_ENDPOINT", ("http", "https")), ("INTERNAL_URL", ("http", "https"))):
        url = urlsplit(env[key])
        if url.scheme not in schemes or not url.hostname:
            raise ValueError(f"{key} must be a valid URL.")
    users = json.loads(env["USERS_JSON"])
    admins = json.loads(env["ADMIN_USERS_JSON"])
    if not isinstance(users, dict) or not users or not isinstance(admins, list) or not set(admins)<=users.keys():
        raise ValueError("Check the user and administrator lists.")
    if int(env["MAX_JOBS"]) < 1 or len(env["WORKER_SECRET"].encode()) < 32:
        raise ValueError("MAX_JOBS must be positive and WORKER_SECRET must be at least 32 bytes.")
    if not all(isinstance(v, str) for v in env.values()):
        raise ValueError("All env values must be strings.")


def ingress(config):
    host = urlsplit(config["env"]["PUBLIC_ORIGIN"]).hostname
    public = ["/", "/storage", "/sessions", "/settings", "/runs", "/admin", "/publish", "/p", "/static", "/assets", "/health"]
    paths = [{"path": path, "pathType": "Exact" if path == "/" else "Prefix",
              "backend": {"service": {"name": "web", "port": {"number": 8080}}}} for path in public]
    return {"apiVersion": "networking.k8s.io/v1", "kind": "Ingress",
            "metadata": {"name": "tracepilot", "namespace": "analysis",
                         "annotations":{"nginx.ingress.kubernetes.io/proxy-body-size":"1025m",
                                        "nginx.ingress.kubernetes.io/proxy-request-buffering":"off",
                                        "nginx.ingress.kubernetes.io/proxy-read-timeout":"900",
                                        "nginx.ingress.kubernetes.io/proxy-send-timeout":"900"}},
            "spec": {"ingressClassName": config["ingress_class"],
                     "tls": [{"hosts": [host], "secretName": config["tls_secret"]}],
                     "rules": [{"host": host, "http": {"paths": paths}}]}}


class RunState(HTMLParser):
    """Read the turn state from the same session fragment the browser polls."""

    def __init__(self, key):
        super().__init__()
        self.key = key
        self.state = None

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if tag == "div" and fields.get("class") == "turn" and fields.get("data-request-key") == self.key:
            self.state = fields.get("data-state")


def verify_analysis(request, post_form, origin, store, timeout):
    key = str(uuid4())
    session = "/sessions/" + key
    prompt = ("Run the bundled sales analysis in this workspace using `python3 analyze.py`. "
              "The script reads sales.csv and writes report.json in the workspace root. "
              "Keep that report file and summarize the script's output.")
    location = post_form("/sessions", storage=store.removeprefix("/storage/"), key=key, prompt=prompt,
                         tool_selection="1", skills_selection="1")
    if location != session:
        raise ValueError("Unexpected response to verification chat submission.")
    print("Waiting for the analysis Job at", origin + session, flush=True)
    deadline = time.monotonic() + timeout
    state = None
    while (remaining := deadline - time.monotonic()) > 0:
        with request(session + "?fragment=1", timeout=min(30, remaining)) as response:
            turn = RunState(key)
            turn.feed(response.read().decode("utf-8"))
            state = turn.state
        # The controller only publishes success after the Job completes and the worker saves its result.
        if state == "succeeded":
            break
        if state in ("failed", "canceled"):
            raise ValueError(f"Verification analysis {state}. See {origin + session}.")
        time.sleep(min(2, max(0, deadline - time.monotonic())))
    else:
        raise ValueError(f"Verification analysis timed out after {timeout}s (last state: {state or 'unavailable'}). "
                         f"See {origin + session}.")

    with request(store + "/download?path=report.json") as response:
        report = response.read(500001)
    if len(report) > 500000:
        raise ValueError("Verification report exceeds 500 KB.")
    try:
        rows = json.loads(report)["rows"]
        totals = [row[:2] for row in rows]
    except (UnicodeError, ValueError, TypeError, KeyError, RecursionError):
        raise ValueError("Could not read monthly totals from the downloaded verification report.") from None
    if totals != SALES_TOTALS:
        raise ValueError("The downloaded verification report does not match the expected monthly totals.")
    print("Analysis Job completed and report.json verified (total revenue KRW 4,300,000).")


def verify(config, run_timeout=None):
    """Exercise the public HTTPS endpoint as a user and optionally run an analysis."""
    origin = config["env"]["PUBLIC_ORIGIN"]
    user = input("Verification user ID: ").strip()
    password = getpass.getpass("Password: ")
    auth = base64.b64encode(f"{user}:{password}".encode()).decode()

    class NoRedirect(HTTPRedirectHandler):
        def redirect_request(self, *args):
            return None

    opener = build_opener(NoRedirect())

    def request(path, body=None, content_type=None, expected=200, timeout=30):
        headers = {"Authorization": "Basic " + auth, "Origin": origin}
        if content_type:
            headers["Content-Type"] = content_type
        req = Request(origin + path, data=body, headers=headers)
        try:
            response = opener.open(req, timeout=timeout)
        except HTTPError as error:
            response = error
        if response.status != expected:
            response.close()
            raise ValueError(f"Verification request to {path} returned HTTP {response.status} (expected {expected}).")
        return response

    def post_form(path, **fields):
        with request(path, urlencode(fields).encode(), "application/x-www-form-urlencoded", expected=302) as response:
            return response.headers.get("Location", "")

    def upload(store, filenames):
        boundary = uuid4().hex
        parts = []
        for filename, contents in filenames.items():
            parts.append((f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
                          'Content-Type: application/octet-stream\r\n\r\n').encode() + contents + b"\r\n")
        body = b"".join(parts) + f"--{boundary}--\r\n".encode()
        with request(store + "/files", body, "multipart/form-data; boundary=" + boundary, expected=302) as response:
            if response.headers.get("Location") not in (store, store + "?folder="):
                raise ValueError("Unexpected response to verification fixture upload.")

    with request("/health") as response:
        if response.read() != b"ok":
            raise ValueError("Check the public health response.")
    name = "Installation verification " + uuid4().hex[:8]
    location = post_form("/storage", name=name)
    try:
        store = "/storage/" + str(UUID(location.removeprefix("/storage/")))
        if store != location:
            raise ValueError
    except ValueError:
        raise ValueError("Unexpected response to verification workspace creation.") from None
    if run_timeout is not None:
        print(f"Created verification workspace {name} at {origin + store}", flush=True)
    sample = (SALES_FIXTURE / "sales.csv").read_bytes()
    files = {"sales.csv": sample}
    if run_timeout is not None:
        files["analyze.py"] = (SALES_FIXTURE / "analyze.py").read_bytes()
    upload(store, files)
    with request(store + "/download?path=sales.csv") as response:
        if response.read() != sample:
            raise ValueError("Downloaded data differs from the original.")
    print("Login, storage creation, and file round-trip verified.", origin + store)
    if run_timeout is not None:
        verify_analysis(request, post_form, origin, store, run_timeout)
        if post_form(store + "/delete", confirm_name=name) != "/?view=files":
            raise ValueError("Unexpected response to verification workspace deletion.")
        print("Verification workspace removed.")


def launch(action, config, run_timeout=None):
    env = config["env"]
    if action == "check":
        print("Configuration format verified.")
        return
    if action == "verify":
        verify(config, run_timeout)
        return
    if action == "build":
        for target, image in (("web", config["web_image"]), ("worker", env["WORKER_IMAGE"])):
            command = ["docker", "build", "--target", target, "-t", image]
            if target == "worker":
                version = config.get("pi_version", "")
                command += ["--build-arg", "PI_VERSION=" + (version or "latest")]
                if version in ("", "latest"):
                    command += ["--build-arg", "PI_CACHE_BUST=" + uuid4().hex]
            subprocess.run([*command, str(ROOT)], check=True)
            subprocess.run(["docker", "push", image], check=True)
        return
    kubectl = ["kubectl", "--context", config["context"]]
    def k(*args, **kwargs):
        return subprocess.run([*kubectl, *args], check=True, **kwargs)
    if action == "deploy":
        k("get", "runtimeclass", env["RUNTIME_CLASS"], "-o", "name")
        k("get", "ingressclass", config["ingress_class"], "-o", "name")
        k("apply", "-f", str(DEPLOY / "platform.yaml"))
        k("-n", "analysis", "get", "secret", config["tls_secret"], "-o", "name")
        data = {key: base64.b64encode(value.encode()).decode() for key, value in env.items()}
        secret = {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "analysis-config", "namespace": "analysis"},
                  "type": "Opaque", "data": data}
        # A validation error may contain Secret data. Keep kubectl diagnostics private here.
        result = subprocess.run([*kubectl, "apply", "--server-side", "--field-manager=tracepilot", "-f", "-"],
                                input=json.dumps(secret), text=True, capture_output=True)
        if result.returncode:
            raise ValueError("Failed to apply the analysis-config Secret. Check deployment account permissions and field ownership.")
        manifests = (DEPLOY / "service.yaml").read_text()
        manifests = manifests.replace("image: analysis-web:release", "image: " + json.dumps(config["web_image"]))
        revision = hashlib.sha256(json.dumps(env, sort_keys=True).encode()).hexdigest()
        manifests = manifests.replace("    metadata: {labels:", '    metadata: {annotations: {tracepilot-config: "' + revision + '"}, labels:')
        k("apply", "-f", "-", input=manifests, text=True)
        k("apply", "-f", "-", input=json.dumps(ingress(config)), text=True)
    for name in ("web", "controller"):
        k("-n", "analysis", "rollout", "status", "deployment/" + name, "--timeout=300s")
    k("-n", "analysis", "get", "ingress", "tracepilot")
    print("Deployment status verified. Access URL:", env["PUBLIC_ORIGIN"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["init", "check", "build", "deploy", "status", "verify"])
    parser.add_argument("--config", type=Path, default=Path("tracepilot.local.json"))
    parser.add_argument("--run-analysis", action="store_true",
                        help="with verify, run the sales fixture through the deployed model and analysis Job")
    parser.add_argument("--run-timeout", type=int, metavar="SECONDS",
                        help="how long to wait for analysis completion (default 600)")
    args = parser.parse_args()
    if args.run_analysis and args.action != "verify":
        parser.error("--run-analysis requires the verify action")
    if args.run_timeout is not None and (not args.run_analysis or args.run_timeout < 1):
        parser.error("--run-timeout requires --run-analysis and a positive number of seconds")
    if args.action == "init":
        initial_config(args.config)
    else:
        config = json.loads(args.config.read_text())
        validate(config)
        launch(args.action, config, run_timeout=(args.run_timeout or 600) if args.run_analysis else None)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))

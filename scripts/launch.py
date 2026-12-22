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
if __package__ in (None, ""):
    sys.path.insert(0, str(ROOT))
from service.runtime_registries import catalog as registry_catalog

DEPLOY = ROOT / "deploy"
TEMPLATE = DEPLOY / "minio.example.json"
DEFAULT_PI_VERSION = "1.10.0"
SALES_FIXTURE = ROOT / "examples/sales"
SALES_TOTALS = [["2026-01", 1200000], ["2026-02", 1450000], ["2026-03", 1650000]]


def initial_config(path):
    provider = input("Identity provider module:factory (leave blank for Basic authentication): ").strip()
    config = json.loads(TEMPLATE.read_text())
    if provider:
        config["env"]["TRACEPILOT_IDENTITY_PROVIDER"] = provider
        directory = input("Directory provider module:factory (leave blank for default): ").strip()
        if directory:
            config["env"]["TRACEPILOT_DIRECTORY_PROVIDER"] = directory
        config["env"].pop("USERS_JSON", None)
        admin = input("Administrator IDs, comma-separated (leave blank for none): ").strip()
        config["env"]["ADMIN_USERS_JSON"] = json.dumps([item.strip() for item in admin.split(",") if item.strip()])
    else:
        user = input("Initial administrator ID: ").strip()
        password = getpass.getpass("Administrator password: ")
        if not user or not password or password != getpass.getpass("Confirm password: "):
            raise ValueError("Administrator ID and matching passwords are required.")
        salt = secrets.token_hex(16)
        digest = hashlib.scrypt(password.encode(), salt=salt.encode(), n=32768, r=8, p=1, maxmem=64 << 20)
        config["env"].update(USERS_JSON=json.dumps({user: f"scrypt:32768:8:1${salt}${digest.hex()}"}),
                             ADMIN_USERS_JSON=json.dumps([user]))
    config["env"]["WORKER_SECRET"] = secrets.token_hex(32)
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as handle:
        json.dump(config, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    print(f"{path} created. Fill in the empty settings.")


def validate(config):
    required = json.loads(TEMPLATE.read_text())
    env = config["env"]
    build_options(config)
    for key in required:
        if key not in ("env", "pi_version") and not str(config.get(key, "")).strip():
            raise ValueError(f"{key} is required.")
    pi_version = config.get("pi_version", "")
    if not isinstance(pi_version, str) or (pi_version not in ("", "latest") and not re.fullmatch(r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?", pi_version)):
        raise ValueError("pi_version must be latest or an exact npm version (for example, 1.10.0).")
    replicas = config.get("web_replicas", 1)
    if type(replicas) is not int or not 1 <= replicas <= 20:
        raise ValueError("web_replicas must be a whole number from 1 to 20.")
    streams = config.get("event_streams", 0)
    if type(streams) is not int or not 0 <= streams <= 1000:
        raise ValueError("event_streams must be a whole number from 0 to 1000.")
    git_options(config)
    if streams and not all(str(env.get(key, "")).lower() in ("1", "true") for key in ("TRACEPILOT_INTEGRATION_API", "TRACEPILOT_PERSONAL_TOKENS")):
        raise ValueError("event_streams requires TRACEPILOT_INTEGRATION_API and TRACEPILOT_PERSONAL_TOKENS.")
    identity_provider = env.get("TRACEPILOT_IDENTITY_PROVIDER", "")
    external_identity = isinstance(identity_provider, str) and bool(identity_provider.strip())
    database_secret = config.get("database_secret")
    if database_secret is not None:
        if (not isinstance(database_secret, dict) or set(database_secret) != {"name", "key"}
                or not isinstance(database_secret["name"], str) or len(database_secret["name"]) > 253
                or not re.fullmatch(r"[a-z0-9](?:[-a-z0-9.]*[a-z0-9])?", database_secret["name"])
                or any(not part or len(part) > 63 or not re.fullmatch(r"[a-z0-9](?:[-a-z0-9]*[a-z0-9])?", part) for part in database_secret["name"].split("."))
                or database_secret["name"] == "analysis-config"
                or not isinstance(database_secret["key"], str) or len(database_secret["key"]) > 253
                or not re.fullmatch(r"[-._A-Za-z0-9]+", database_secret["key"])):
            raise ValueError("database_secret must contain a valid existing Secret name and key (other than analysis-config).")
        if env.get("DATABASE_URL"):
            raise ValueError("Use either database_secret or env.DATABASE_URL, not both.")
    for key in required["env"]:
        if (external_identity and key in ("USERS_JSON", "ADMIN_USERS_JSON")) or (database_secret is not None and key == "DATABASE_URL"):
            continue
        if not isinstance(env.get(key), str) or not env[key].strip():
            raise ValueError(f"env.{key} is required.")
    origin = urlsplit(env["PUBLIC_ORIGIN"])
    if origin.scheme != "https" or not origin.hostname or origin.username or origin.password or origin.path or origin.query or origin.fragment:
        raise ValueError("PUBLIC_ORIGIN must be an HTTPS origin without a path.")
    for key, schemes in (("DATABASE_URL", ("postgres", "postgresql")), ("MODEL_URL", ("http", "https")),
                         ("S3_ENDPOINT", ("http", "https")), ("INTERNAL_URL", ("http", "https"))):
        if key == "DATABASE_URL" and database_secret is not None:
            continue
        url = urlsplit(env[key])
        if url.scheme not in schemes or not url.hostname:
            raise ValueError(f"{key} must be a valid URL.")
    for key in ("TRACEPILOT_IDENTITY_PROVIDER", "TRACEPILOT_DIRECTORY_PROVIDER"):
        value = env.get(key, "")
        if key in env and (not isinstance(value, str) or not re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*:[A-Za-z_]\w*", value)):
            raise ValueError(f"env.{key} must be a module:factory reference.")
    users = json.loads(env.get("USERS_JSON", "{}"))
    admins = json.loads(env.get("ADMIN_USERS_JSON", "[]"))
    def valid_id(value):
        return (isinstance(value, str) and bool(value) and value == value.strip()
                and all(ord(c) >= 32 and c != "\x7f" and not 0xd800 <= ord(c) <= 0xdfff for c in value))
    if (not isinstance(users, dict) or not all(valid_id(uid) and isinstance(value, str) for uid, value in users.items())
            or not isinstance(admins, list) or not all(valid_id(uid) for uid in admins)
            or (not external_identity and (not users or not set(admins) <= users.keys()))):
        raise ValueError("Check the user and administrator lists.")
    if int(env["MAX_JOBS"]) < 1 or len(env["WORKER_SECRET"].encode()) < 32:
        raise ValueError("MAX_JOBS must be positive and WORKER_SECRET must be at least 32 bytes.")
    if not all(isinstance(v, str) for v in env.values()):
        raise ValueError("All env values must be strings.")
    registry_catalog(env)
    try:
        images = json.loads(env.get("RUNTIME_IMAGE_CATALOG_JSON") or "{}")
    except json.JSONDecodeError:
        raise ValueError("RUNTIME_IMAGE_CATALOG_JSON must be a JSON object.") from None
    if not isinstance(images, dict) or any(not isinstance(k, str) or not isinstance(v, str) or not v or
            len(v) > 2048 or any(c.isspace() or ord(c) < 32 for c in v) for k, v in images.items()):
        raise ValueError("RUNTIME_IMAGE_CATALOG_JSON must map profile IDs to image references.")


def git_options(config):
    """Settings of the process that holds the Git keys, or None when workspaces cannot be connected to repositories."""
    if config.get("git_connections", False) is not True:
        if config.get("git_connections", False) is not False:
            raise ValueError("git_connections must be true or false.")
        return None
    secret = config.get("git_key_secret")
    if not isinstance(secret, str) or len(secret.encode()) < 32:
        raise ValueError("git_key_secret must be at least 32 bytes. Create one with: python3 -c 'import secrets; print(secrets.token_hex(32))'")
    if "TRACEPILOT_GIT_KEY_SECRET" in config["env"]:
        raise ValueError("Set git_key_secret at the top level, not in env. The web service must not hold it.")
    values = {"TRACEPILOT_GIT_KEY_SECRET": secret}
    app = config.get("github_app")
    if app is not None:
        if not isinstance(app, dict) or set(app) != {"id", "key_file"} or not str(app["id"]).strip() or not Path(str(app["key_file"])).is_file():
            raise ValueError("github_app must contain the id of the GitHub App and key_file, an existing private key file.")
        values.update(TRACEPILOT_GITHUB_APP_ID=str(app["id"]).strip(), GITHUB_APP_KEY=Path(app["key_file"]).read_text())
    return values


def service_env(config):
    """Environment of the web service and the processes that share its settings."""
    return {**config["env"], **({"TRACEPILOT_GIT_CONNECTIONS": "true"} if git_options(config) else {})}


def build_options(config):
    """Return optional BuildKit mirror settings without embedding credentials in images."""
    options = config.get("build", {})
    if not isinstance(options, dict) or set(options) - {"web_base_image", "worker_base_image", "pip_config_file", "npm_config_file"}:
        raise ValueError("Invalid build settings.")
    args = []
    for key, arg in (("web_base_image", "WEB_BASE_IMAGE"), ("worker_base_image", "WORKER_BASE_IMAGE")):
        if key in options:
            value = options[key]
            if not isinstance(value, str) or not value or any(c.isspace() or ord(c) < 32 for c in value):
                raise ValueError(f"Invalid build.{key}.")
            args += ["--build-arg", f"{arg}={value}"]
    for key, secret_id in (("pip_config_file", "pip_config"), ("npm_config_file", "npm_config")):
        if key in options:
            value = options[key]
            if not isinstance(value, str) or not value or "," in value or not Path(value).is_file():
                raise ValueError(f"build.{key} must name an existing file without commas.")
            args += ["--secret", f"id={secret_id},src={value}"]
    return args


def ingress(config):
    host = urlsplit(config["env"]["PUBLIC_ORIGIN"]).hostname
    public = ["/", "/jobs", "/notifications", "/schedules", "/storage", "/sessions", "/settings", "/runs", "/admin", "/runtime-profiles", "/publish", "/p", "/static", "/assets", "/health", "/auth", "/directory"]
    if config["env"].get("TRACEPILOT_INTEGRATION_API","").lower() in ("1","true"):
        public.append("/api/v1")
    paths = [{"path": path, "pathType": "Exact" if path == "/" else "Prefix",
              "backend": {"service": {"name": "web", "port": {"number": 8080}}}} for path in public]
    if config.get("event_streams"):
        # The longest matching prefix wins over /api/v1.
        paths.append({"path": "/api/v1/streams", "pathType": "Prefix",
                      "backend": {"service": {"name": "streams", "port": {"number": 8080}}}})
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
    cookie = os.environ.get("TRACEPILOT_VERIFY_COOKIE", "")
    bearer = os.environ.get("TRACEPILOT_VERIFY_BEARER", "")
    if cookie and bearer:
        raise ValueError("Set only one of TRACEPILOT_VERIFY_COOKIE and TRACEPILOT_VERIFY_BEARER.")
    if cookie or bearer:
        credential = cookie or bearer
        if "\r" in credential or "\n" in credential:
            raise ValueError("Verification credentials must be a single line.")
        auth_headers = {"Cookie": cookie} if cookie else {"Authorization": "Bearer " + bearer}
    else:
        user = input("Verification user ID: ").strip()
        password = getpass.getpass("Password: ")
        auth = base64.b64encode(f"{user}:{password}".encode()).decode()
        auth_headers = {"Authorization": "Basic " + auth}

    class NoRedirect(HTTPRedirectHandler):
        def redirect_request(self, *args):
            return None

    opener = build_opener(NoRedirect())

    def request(path, body=None, content_type=None, expected=200, timeout=30):
        headers = {**auth_headers, "Origin": origin}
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


def service_manifests(config):
    """Render deploy/service.yaml for this configuration."""
    manifests = (DEPLOY / "service.yaml").read_text()
    references = 3
    if config.get("event_streams"):
        streams, limit = (DEPLOY / "streams.yaml").read_text(), '{name: TRACEPILOT_API_STREAMS, value: "300"}'
        if streams.count(limit) != 1:
            raise ValueError("Expected one stream limit in stream manifest.")
        manifests += "---\n" + streams.replace(limit, limit.replace("300", str(config["event_streams"])))
        references += 2
    git = git_options(config)
    if git:
        manifests += "---\n" + (DEPLOY / "git-connections.yaml").read_text()
        references += 2
    manifests = manifests.replace("image: analysis-web:release", "image: " + json.dumps(config["web_image"]))
    reference = config.get("database_secret", {"name": "analysis-config", "key": "DATABASE_URL"})
    old_ref = "{name: analysis-config, key: DATABASE_URL}"
    new_ref = "{name: " + json.dumps(reference["name"]) + ", key: " + json.dumps(reference["key"]) + "}"
    if manifests.count(old_ref) != references:
        raise ValueError(f"Expected {references} DATABASE_URL Secret references in service manifest.")
    manifests = manifests.replace(old_ref, new_ref)
    revision = hashlib.sha256(json.dumps({"env": service_env(config), "database_secret": reference, **({"git": git} if git else {})}, sort_keys=True).encode()).hexdigest()
    manifests = manifests.replace("    metadata: {labels:", '    metadata: {annotations: {tracepilot-config: "' + revision + '"}, labels:')
    replicas = config.get("web_replicas", 1)
    web = "metadata: {name: web, namespace: analysis}\nspec:\n  replicas: "
    if manifests.count(web + "1\n") != 1:
        raise ValueError("Expected one web replica count in service manifest.")
    manifests = manifests.replace(web + "1\n", web + str(replicas) + "\n")
    if replicas > 1:
        manifests += "---\n" + (DEPLOY / "web-availability.yaml").read_text()
    return manifests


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
            command = ["docker", "build", "--target", target, "-t", image, *build_options(config)]
            if target == "web" and git_options(config):
                command += ["--build-arg", "WITH_GIT_MIRRORS=true"]
            if target == "worker":
                version = config.get("pi_version") or DEFAULT_PI_VERSION
                command += ["--build-arg", "PI_VERSION=" + version]
                if version == "latest":
                    command += ["--build-arg", "PI_CACHE_BUST=" + uuid4().hex]
            subprocess.run([*command, str(ROOT)], check=True)
            subprocess.run(["docker", "push", image], check=True)
        return
    kubectl = ["kubectl", "--context", config["context"]]
    def k(*args, **kwargs):
        return subprocess.run([*kubectl, *args], check=True, **kwargs)
    if action == "deploy":
        manifests = service_manifests(config)
        version = json.loads(k("get", "--raw", "/version", capture_output=True, text=True).stdout)
        if (int(version["major"]), int(re.match(r"\d+", version["minor"])[0])) < (1, 29):
            raise ValueError("Kubernetes 1.29 or later is required. Older versions cannot start runs that use project roles.")
        k("get", "runtimeclass", env["RUNTIME_CLASS"], "-o", "name")
        k("get", "ingressclass", config["ingress_class"], "-o", "name")
        k("apply", "-f", str(DEPLOY / "platform.yaml"))
        k("-n", "analysis", "get", "secret", config["tls_secret"], "-o", "name")
        secret_env = {key: value for key, value in service_env(config).items() if key != "DATABASE_URL" or config.get("database_secret") is None}
        for name, values in (("analysis-config", secret_env), ("git-connections", git_options(config))):
            if values is None:
                continue
            data = {key: base64.b64encode(value.encode()).decode() for key, value in values.items()}
            secret = {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": name, "namespace": "analysis"},
                      "type": "Opaque", "data": data}
            # A validation error may contain Secret data. Keep kubectl diagnostics private here.
            result = subprocess.run([*kubectl, "apply", "--server-side", "--field-manager=tracepilot", "-f", "-"],
                                    input=json.dumps(secret), text=True, capture_output=True)
            if result.returncode:
                raise ValueError(f"Failed to apply the {name} Secret. Check deployment account permissions and field ownership.")
        k("apply", "-f", "-", input=manifests, text=True)
        k("apply", "-f", "-", input=json.dumps(ingress(config)), text=True)
    for name in ("web", "controller", *(("streams",) if config.get("event_streams") else ()), *(("git-connections",) if git_options(config) else ())):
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

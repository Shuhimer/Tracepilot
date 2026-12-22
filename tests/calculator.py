"""Role calculations: only the sent files are present, and the code cannot reach the service, the network or later calculations."""
import os
from pathlib import Path
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from unittest.mock import patch
from uuid import uuid4

from service import calculator, controller


def start(**environment):
    # As in the deployment, the service has another user than the caller when the test may change users.
    user = {"user": 10002, "group": 10002, "extra_groups": []} if os.geteuid() == 0 else {}
    return subprocess.Popen([sys.executable, Path(calculator.__file__).resolve()], env={**os.environ, **environment}, cwd="/", **user)


def refused(call, *arguments):
    try:
        call(*arguments)
    except calculator.Unavailable as error:
        return str(error)
    raise AssertionError("The calculation was accepted")


def check_service():
    with TemporaryDirectory() as directory:
        root = Path(directory)
        sales, other = root / "sales.csv", root / "secret.csv"
        sales.write_text("1\n2\n3\n")
        other.write_text("private")
        files = {"data/sales.csv": sales}
        run = lambda code, files=files: calculator.run(code, files)

        assert run("print(sum(int(x) for x in open('data/sales.csv')))") == "6\n"
        assert run("import os\nprint([os.path.join(a, x) for a, _, b in os.walk('.') for x in b], 'RUN_TOKEN' in os.environ)") == "['./data/sales.csv'] False\n"
        # Changes stay in the copy, and the next calculation starts clean.
        assert run("import os\nopen('data/sales.csv', 'w').write('9')\nopen('left', 'w').write('x')\nprint(os.getcwd())")
        assert run("import os\nprint(os.path.exists('left'), open('data/sales.csv').read().split())") == "False ['1', '2', '3']\n"
        assert sales.read_text() == "1\n2\n3\n"

        # No sockets, so neither the network nor the worker's local services. Memory of other containers is closed too.
        assert run("import socket\ntry: socket.socket()\nexcept PermissionError: print('closed')") == "closed\n"
        assert run("import socket\ntry: socket.socket(socket.AF_UNIX)\nexcept PermissionError: print('closed')") == "closed\n"
        code = """import ctypes, os
libc = ctypes.CDLL(None, use_errno=True)
print([call(*values) and ctypes.get_errno() for call, values in
       ((libc.shmget, (0, 4096, 0o1666)), (libc.msgget, (0, 0o1666)), (libc.ptrace, (16, os.getppid(), 0, 0)))])
for name in ("environ", "mem", "fd"):
    try:
        path = f"/proc/{os.getppid()}/{name}"
        os.listdir(path) if name == "fd" else open(path, "rb").read(1)
        print("open", name)
    except PermissionError:
        pass"""
        assert run(code) == "[1, 1, 1]\n", run(code)
        # Child processes inherit the limits. Ordinary parallel work still runs.
        assert run("import subprocess, sys\nprint(subprocess.run([sys.executable, '-c', 'import socket; socket.socket()'], capture_output=True).returncode)") == "1\n"
        assert run("from concurrent.futures import ProcessPoolExecutor as P\nif __name__ == '__main__':\n  with P(2) as p: print(list(p.map(abs, [-1, -2])))") == "[1, 2]\n"

        assert "output shortened" in run("print('x' * 99999)")
        assert run("raise SystemExit(3)") == "\n[exit status 3]"
        assert "ZeroDivisionError" in run("1 / 0")
        assert run("print('한글')", {}) == "한글\n"
        # Background processes end with the calculation.
        marker = uuid4().hex
        run(f"import subprocess, sys\nsubprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)', '{marker}'])")
        assert marker not in subprocess.run(["ps", "ax", "-o", "args"], capture_output=True, text=True, check=True).stdout

        for name in ("../escape", "/tmp/escape", ""):
            assert "invalid file name" in refused(run, "print(1)", {name: other}), name
        with patch.object(calculator, "INPUT", 3):
            assert "larger than" in refused(run, "print(1)")
        assert "could not start" in refused(run, "print(1)#" + "x" * 200000)


def check_cleanup():
    with TemporaryDirectory() as directory:
        folder = Path(directory)
        (folder / "a/b").mkdir(parents=True)
        (folder / "a/b/file").touch()
        (folder / "link").symlink_to("/etc")
        (folder / "a/b").chmod(0)
        (folder / "a").chmod(0)
        calculator.clear(folder)
        assert not list(folder.iterdir()) and Path("/etc/passwd").exists()


def check_pod():
    """Only runs that can call a project role get the container, and it receives nothing from the run."""
    settings = dict(INTERNAL_URL="http://web", WORKER_IMAGE="worker", MODEL_ID="m", RUNTIME_CLASS="sandbox", S3_BUCKET="b",
                    WORKER_SECRET="s", RUNTIME_IMAGE_CATALOG_JSON='{"p": "custom"}', RUNTIME_ENV_CONFIG_MAP="settings")
    profile = {"id": "p", "cpu_millis": 1000, "memory_mib": 1024, "temporary_mib": 256, "timeout_seconds": 60}
    roles = {"project_roles": {"project-1": {}}}

    def pod(probe=False, **run):
        with patch.dict(os.environ, settings), patch.object(controller, "ensure", lambda create, body: body):
            class Api:
                create_namespaced_job = None
            return controller.schedule(None, Api, {"id": uuid4(), "storage_id": uuid4(), **run}, probe=probe, profile=profile)["spec"]["template"]["spec"]

    for run in ({}, {"tool_settings": None}, {"tool_settings": {"project_roles": {}}}, {"tool_settings": roles, "execution_mode": "plan"},
                {"tool_settings": roles, "probe": True}):
        assert "initContainers" not in pod(**run) and len(pod(**run)["volumes"]) == 2, run
    selected = pod(tool_settings=roles, execution_mode="review")
    container, = selected["initContainers"]
    analysis, = selected["containers"]
    assert container["restartPolicy"] == "Always" and container["image"] == "worker" and analysis["image"] == "custom"
    assert "env" not in container and "envFrom" not in container
    security = container["securityContext"]
    assert security["runAsUser"] != selected["securityContext"]["runAsUser"] and not security["allowPrivilegeEscalation"]
    assert security["readOnlyRootFilesystem"] and security["capabilities"] == {"drop": ["ALL"]}
    # No volume is common to both containers, and shared memory is separate.
    mounts = {mount["name"]: mount["mountPath"] for mount in container["volumeMounts"]}
    assert set(mounts.values()) == {"/tmp", "/dev/shm"} and not set(mounts) & {mount["name"] for mount in analysis["volumeMounts"]}
    assert set(mounts) <= {volume["name"] for volume in selected["volumes"]}
    assert selected["volumes"][1]["emptyDir"]["sizeLimit"] == "256Mi"


def main():
    check_pod()
    check_cleanup()
    with patch.object(calculator.time, "sleep"):
        assert "not running" in refused(calculator.run, "print(1)", {})
    process = start(RUN_TOKEN="private")
    try:
        check_service()
    finally:
        process.send_signal(signal.SIGTERM)
        assert process.wait(timeout=10) == 0
    print("Role calculations are separate from the run, the network and each other.")


if __name__ == "__main__":
    main()

"""Runs the calculations that project roles ask for, in a container of its own.

The controller adds this container only to runs with project roles. It has another user ID, no workspace,
no credentials and no access to the agent's processes. A request holds the code and the selected files.
Nothing remains after the answer. It only uses the standard library."""
import ctypes
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path, PurePosixPath
import platform
import resource
import signal
from socketserver import TCPServer
import struct
import subprocess
import tempfile
import time

PORT = 8971
OUTPUT = 12000
SECONDS = 45
INPUT = 256 * 1024 ** 2
CODE = 1024 ** 2
SCRATCH = (Path("/tmp"), Path("/dev/shm"))
# Architecture marker, then socket, ptrace, io_uring_setup, and the calls for shared memory, messages and
# semaphores (shmget shmat msgget msgsnd msgrcv semget semop mq_open), which containers of a pod have in common.
CALLS = {"x86_64": (0xC000003E, 41, 101, 425, 29, 30, 68, 69, 70, 64, 65, 240),
         "aarch64": (0xC00000B7, 198, 117, 425, 194, 196, 186, 189, 188, 190, 193, 180)}
libc = ctypes.CDLL(None, use_errno=True)


class Unavailable(Exception):
    """The calculation could not run. The message goes to the role's model."""


def run(code, files):
    """Send code and {name: path} to the calculation container and return the printed text."""
    header = {"code": code, "files": [[name, path.stat().st_size] for name, path in files.items()]}
    total = sum(size for _, size in header["files"])
    if total > INPUT:
        raise Unavailable(f"The files are larger than {INPUT // 1024 ** 2} MiB in total. Ask for smaller files.")
    head = json.dumps(header).encode()
    # Only one calculation runs at a time. Up to two other roles can be ahead of this one.
    connection = HTTPConnection("127.0.0.1", PORT, timeout=SECONDS * 4)
    try:
        for attempt in range(40):
            try:
                connection.connect()
                break
            except ConnectionRefusedError:
                # The container starts with the run, and again after it runs out of memory.
                if attempt == 39:
                    raise
                time.sleep(.5)
        connection.putrequest("POST", "/")
        connection.putheader("Content-Length", str(len(head) + 1 + total))
        connection.endheaders(head + b"\n")
        for (name, size), path in zip(header["files"], files.values()):
            with path.open("rb") as source:
                while size and (part := source.read(min(size, 1024 ** 2))):
                    connection.send(part)
                    size -= len(part)
                if size:
                    raise Unavailable("A file changed while it was read. Try again.")
        response = connection.getresponse()
        answer = json.loads(response.read())
        if response.status != 200:
            raise Unavailable(answer["error"])
        return answer["output"]
    except ConnectionRefusedError as error:
        raise Unavailable("The calculation container is not running.") from error
    except (OSError, HTTPException, ValueError, KeyError) as error:
        raise Unavailable("The calculation was stopped. It may have used too much memory.") from error
    finally:
        connection.close()


def closed_filter():
    """A seccomp program that refuses sockets, tracing and memory shared with other containers."""
    try:
        machine, *refused = CALLS[platform.machine()]
    except KeyError:
        raise OSError(f"Calculations do not support {platform.machine()}") from None
    load, equal, above, result = 0x20, 0x15, 0x35, 0x06
    deny = 5 + len(refused)
    program = [(load, 0, 0, 4), (equal, 0, deny - 2, machine), (load, 0, 0, 0),
               (above, deny - 4, 0, 0x40000000)]
    program += [(equal, deny - len(program) - 1 - n, 0, number) for n, number in enumerate(refused)]
    program += [(result, 0, 0, 0x7FFF0000), (result, 0, 0, 0x00050000 | 1)]
    return b"".join(struct.pack("HBBI", *line) for line in program)


class Program(ctypes.Structure):
    _fields_ = [("length", ctypes.c_ushort), ("lines", ctypes.c_char_p)]


def prctl(*values):
    if libc.prctl(*(ctypes.c_ulong(value) if isinstance(value, int) else value for value in values)):
        raise OSError(ctypes.get_errno(), "prctl failed")


def restrict(program):
    """Runs in the child before the code. A failure here stops the calculation."""
    os.setsid()
    resource.setrlimit(resource.RLIMIT_CPU, (30, 30))
    resource.setrlimit(resource.RLIMIT_FSIZE, (50 * 1024 ** 2,) * 2)
    resource.setrlimit(resource.RLIMIT_AS, (2 * 1024 ** 3,) * 2)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    prctl(38, 1, 0, 0, 0)  # PR_SET_NO_NEW_PRIVS
    prctl(22, 2, ctypes.byref(program), 0, 0)  # PR_SET_SECCOMP, SECCOMP_MODE_FILTER


def stop(process):
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait()
    # As the first process of the container, also stop what left the process group.
    while os.getpid() == 1:
        try:
            os.kill(-1, signal.SIGKILL)
            os.waitpid(-1, 0)
        except (ProcessLookupError, ChildProcessError):
            break


def clear(folder):
    """The code may have removed permissions from its own folders."""
    if any(folder.iterdir()):
        subprocess.run(["find", folder, "-mindepth", "1", "-type", "d", "-exec", "chmod", "u+rwx", "{}", ";"],
                       stderr=subprocess.DEVNULL, check=False)
        subprocess.run(["find", folder, "-mindepth", "1", "-delete"], stderr=subprocess.DEVNULL, check=False)
    if any(folder.iterdir()):
        raise OSError("Files of an earlier calculation remain")


def calculate(code, folder):
    environment = {"PATH": os.environ.get("PATH", os.defpath), "HOME": str(folder), "TMPDIR": str(folder), "LANG": "C.UTF-8",
                   "OPENBLAS_NUM_THREADS": "1", "PYTHONDONTWRITEBYTECODE": "1"}
    lines = closed_filter()
    program = Program(len(lines) // 8, lines)
    with tempfile.TemporaryFile() as output:
        process = subprocess.Popen(["python", "-I", "-c", code], cwd=folder, env=environment, stdin=subprocess.DEVNULL,
                                   stdout=output, stderr=subprocess.STDOUT, preexec_fn=lambda: restrict(program))
        try:
            process.wait(timeout=SECONDS)
            status = "" if not process.returncode else f"\n[exit status {process.returncode}]"
        except subprocess.TimeoutExpired:
            status = f"\n[stopped after {SECONDS} seconds]"
        finally:
            stop(process)
        output.seek(0)
        text = output.read(OUTPUT + 1).decode(errors="replace")
    return text[:OUTPUT] + ("\n[output shortened]" if len(text) > OUTPUT else "") + status


class Handler(BaseHTTPRequestHandler):
    timeout = 30

    def do_POST(self):
        try:
            code, answer = 200, {"output": self.calculation()}
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
            code, answer = 400, {"error": f"The calculation could not start: {error}"}
        data = json.dumps(answer).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def calculation(self):
        header = json.loads(self.rfile.readline(CODE * 8))
        code, files = header["code"], header["files"]
        if not isinstance(code, str) or "\0" in code or sum(size for _, size in files) > INPUT:
            raise ValueError("invalid request")
        if os.getpid() == 1:
            for path in SCRATCH:
                clear(path)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            folder = Path(directory)
            for name, size in files:
                path = PurePosixPath(name)
                if path.is_absolute() or ".." in path.parts or not path.parts or size < 0:
                    raise ValueError("invalid file name")
                target = folder / path
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("xb") as output:
                    while size:
                        part = self.rfile.read(min(size, 1024 ** 2))
                        if not part:
                            raise ValueError("incomplete file")
                        output.write(part)
                        size -= len(part)
            return calculate(code, folder)

    def log_message(self, *args):
        """Code and file names stay out of the logs."""


def main():
    # The code has the same user ID as this process. Keep it from reading or changing this process.
    prctl(4, 0, 0, 0, 0)  # PR_SET_DUMPABLE
    signal.signal(signal.SIGTERM, lambda *_: os._exit(0))
    TCPServer.allow_reuse_address = True
    TCPServer(("127.0.0.1", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()

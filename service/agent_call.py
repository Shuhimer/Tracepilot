"""Worker side of a request to an agent: wait for long tasks, save files and pass on role calculations.

Runs inside the worker for @agent mentions and as a script for the Pi tool, so it only uses
the standard library."""
import base64
import json
import os
from pathlib import Path
import re
import sys
import time
import urllib.error
import urllib.request

try:
    from . import calculator
except ImportError:
    import calculator  # Started as a script by a2a.js.

ROLE_ROUNDS = 8


def call(path, data):
    request = urllib.request.Request(os.environ["RUN_URL"] + path, data=json.dumps(data).encode(), headers={
        "Content-Type": "application/json", "Authorization": "Bearer " + os.environ["RUN_TOKEN"]})
    with urllib.request.urlopen(request, timeout=75) as response:
        return response.read()


def deadline():
    """Leave time for the model to use the result before the run ends."""
    try:
        return float(os.environ["TRACEPILOT_AGENT_DEADLINE"])
    except (KeyError, ValueError):
        return time.time() + 480


def ask(send, body, root, *, sleep=time.sleep):
    result = json.loads(send("/a2a", body))
    if "tool_calls" in result:
        return role(send, body, result, root)
    pause, end = 3, deadline()
    while result.get("pending") and time.time() + pause < end:
        sleep(pause)
        pause = min(pause * 1.5, 15)
        result = json.loads(send("/a2a", {"agent": body["agent"], "check": True}))
    if result.pop("pending", False):
        result["note"] = "The agent is still working. Ask for the result in a later request; do not send the task again."
    received = result.pop("files", None)
    if received:
        result["saved_files"] = save(received, result.pop("label", "") or body["agent"], root)
    result.pop("label", None)
    return result


def save(files, label, root):
    """Store received files under new names. The agent chooses neither the folder nor an existing file."""
    folder = root / "agent-files" / (re.sub(r"[^\w -]+", "_", label).strip(" .") or "agent")[:60]
    if any(path.is_symlink() for path in (root / "agent-files", folder)):
        raise ValueError("Unsafe folder")
    folder.mkdir(parents=True, exist_ok=True)
    names = []
    for item in files:
        name = Path(item["name"].replace("\\", "/")).name
        name = re.sub(r"[^\w .()-]+", "_", name).lstrip(". ")[-120:] or "file"
        target, number = folder / name, 2
        while target.exists() or target.is_symlink():
            target, number = folder / f"{Path(name).stem}-{number}{Path(name).suffix}", number + 1
        with target.open("xb") as output:
            output.write(base64.b64decode(item["bytes"], validate=True))
        names.append(target.relative_to(root).as_posix())
    return names


def role(send, body, reply, root):
    """Execute the tools that a project role asks for. The web service keeps its instructions and model."""
    history, work, files = [], [], {}
    for name in reply.get("inputs", []):
        source = root / name
        if not source.is_symlink() and source.is_file() and source.resolve().is_relative_to(root.resolve()):
            files[name] = source
    for _ in range(ROLE_ROUNDS):
        history.append({"role": "assistant", "content": reply.get("text") or "", "tool_calls": reply["tool_calls"]})
        for item in reply["tool_calls"]:
            code = ""
            try:
                code = json.loads(item["arguments"])["code"]
                if not isinstance(code, str) or "\0" in code or len(code) > calculator.CODE:
                    code = ""
                    raise ValueError("invalid code")
                result = calculator.run(code, files)
            except (ValueError, KeyError, TypeError, OSError, calculator.Unavailable) as error:
                result = str(error) if isinstance(error, calculator.Unavailable) else f"The calculation could not start: {error}"
            if code:
                work.append({"code": code[:4000], "output": result[:4000]})
            history.append({"role": "tool", "tool_call_id": item["id"], "content": result})
        reply = json.loads(send("/a2a", {**body, "history": history}))
        if "tool_calls" not in reply:
            break
    return {"state": reply.get("state"), "text": reply.get("text", ""), "calculations": work[-6:]}


def main():
    body = json.load(sys.stdin)
    try:
        result = ask(call, body, Path.cwd())
    except urllib.error.HTTPError as error:
        try:
            message = json.loads(error.read(16384)).get("message")
        except (ValueError, AttributeError, OSError):
            message = None
        result = {"error": message or f"A2A request failed ({error.code})"}
    except (OSError, ValueError, KeyError) as error:
        result = {"error": f"A2A request failed: {error}"}
    json.dump(result, sys.stdout, ensure_ascii=False)


if __name__ == "__main__":
    main()

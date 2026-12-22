"""Pi's JSONL RPC transport and the run-scoped browser mailbox."""

from collections import deque
from contextlib import contextmanager
from datetime import datetime, timezone
from itertools import count
import json
from pathlib import Path
from queue import Empty, Queue
import re
import subprocess
from threading import Thread
import time
from urllib.error import HTTPError

from .i18n import tr

MAX_DIALOG_MS = 900_000
SECRET_NAME = re.compile(r"token|secret|passw|credential|authorization|api.?key|cookie", re.IGNORECASE)
SECRET_VALUE = re.compile(r"(?i)\b(bearer|basic)\s+\S+")
SLASH_COMMAND = re.compile(r"^/([a-zA-Z0-9_.:-]+)(?=\s|$)")


class RunFailure(Exception):
    """Actionable message suitable for the owner of this run."""


def text_content(message):
    content = message.get("content", [])
    if isinstance(content, str):
        return [content]
    return [block["text"] for block in content if block.get("type") == "text"]


@contextmanager
def pi_process(command, cwd, env):
    # Read independently of HTTP polling and writes, which can include full image attachments.
    with subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE) as process:
        output = Queue()

        def read_records():
            try:
                for line in process.stdout:
                    output.put(json.loads(line))
            except (OSError, ValueError) as error:
                output.put(error)
            finally:
                output.put(None)

        reader = Thread(target=read_records, name="pi-rpc-stdout", daemon=True)
        reader.start()
        try:
            yield process.stdin, output
            process.stdin.close()
            if process.wait(timeout=15):
                raise RunFailure(tr("The analysis agent exited unexpectedly. Check the worker CLI and extension settings."))
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
            reader.join(timeout=5)


def masked(value, name=""):
    """Tool arguments for the event log, without values that look like credentials."""
    if SECRET_NAME.search(name):
        return "•••"
    if isinstance(value, dict):
        return {str(key): masked(item, str(key)) for key, item in value.items()}
    if isinstance(value, list):
        return [masked(item, name) for item in value[:20]]
    if isinstance(value, str):
        value = SECRET_VALUE.sub(r"\1 •••", value)
        return value if len(value) <= 300 else value[:300] + "…"
    return value


def server_prefix(key):
    return "mcp__" + re.sub(r"[^a-zA-Z0-9_]", "_", key) + "__"


class PiRun:
    def __init__(self, call, emit, sync_previews, prepare_prompt):
        self.call = call
        self.emit = emit
        self.sync_previews = sync_previews
        self.prepare_prompt = prepare_prompt
        self.answer = []
        self.pending_text = []
        self.text_chunks = 0
        self.last_completion = (0, 0)
        self.last_flush = time.monotonic()
        self.last_stop = None
        self.running = False
        self.status = "running"
        self.inputs = deque()
        self.dialogs = {}
        self.commands = {}
        self.agent_labels = {}
        self.server_labels = {}
        self.tool_starts = {}
        self.used_skills = set()
        self.stats_requested = False
        self.next_id = count()
        self.request = None

    def write(self, record):
        self.stdin.write(json.dumps(record, ensure_ascii=True).encode() + b"\n")
        self.stdin.flush()

    def send(self, command, item=None, **fields):
        request_id = str(next(self.next_id))
        self.request = request_id, command, item
        self.write({"id": request_id, "type": command, **fields})

    def ack(self, item, accepted):
        self.call("/rpc/input", {"id": item["id"], "accepted": accepted})

    def close_dialog(self, dialog_id):
        self.dialogs.pop(dialog_id, None)
        self.call("/rpc/ui/close", {"id": dialog_id})

    def open_dialog(self, record):
        method = record["method"]
        if method == "notify":
            self.emit("tool_error" if record.get("notifyType") == "error" else "output",
                      record.get("message", ""))
        if method not in ("select", "confirm", "input", "editor"):
            return
        if self.request and self.request[1] == "get_commands":
            # Pi 1.7 binds startup hooks before it attaches its RPC stdin reader.
            raise RunFailure(tr("The analysis agent exited unexpectedly. Check the worker CLI and extension settings."))
        dialog = {key: value for key, value in record.items() if key != "type"}
        dialog_id = dialog["id"]
        timeout = min(dialog.get("timeout") or MAX_DIALOG_MS, MAX_DIALOG_MS)
        dialog["timeout"] = timeout
        deadline = time.monotonic() + timeout / 1000
        try:
            self.call("/rpc/ui", dialog)
        except HTTPError as error:
            if error.code not in (400, 413):
                raise
            # An unrenderable dialog must not leave the extension waiting for an answer.
            self.write({"type": "extension_ui_response", "id": dialog_id, "cancelled": True})
            return
        self.dialogs[dialog_id] = method, deadline

    def poll(self):
        for dialog_id, (_, deadline) in tuple(self.dialogs.items()):
            if time.monotonic() >= deadline:
                self.write({"type": "extension_ui_response", "id": dialog_id, "cancelled": True})
                self.close_dialog(dialog_id)
        inflight = self.request[2] if self.request else None
        # The mailbox returns current pending rows, including requests awaiting a Pi response.
        # Replace the backlog so repeated polls never resend work or retain expired inputs.
        self.inputs.clear()
        for item in json.loads(self.call("/rpc/input"))["inputs"]:
            if inflight and item["id"] == inflight["id"]:
                continue
            if item["kind"] != "ui":
                self.inputs.append(item)
                continue
            dialog_id, value = item["ui_id"], item.get("value")
            dialog = self.dialogs.pop(dialog_id, None)
            if dialog is not None:
                fields = ({"cancelled": True} if value is None else
                          {"confirmed": value} if dialog[0] == "confirm" else {"value": value})
                self.write({"type": "extension_ui_response", "id": dialog_id, **fields})
            self.ack(item, dialog is not None)

    def prompt(self, text, item=None):
        try:
            match = SLASH_COMMAND.match(text)
            if match:
                name = match[1]
                source = self.commands.get(name)
                if not name.startswith("skill:") and (source is None or (item and source == "extension")):
                    raise RunFailure(tr("Run slash commands from the command menu in the chat input."))
                if source == "extension" or name.startswith("skill:"):
                    # Pi parses these commands using an ASCII space between name and arguments.
                    args = text[match.end():].lstrip()
                    text = f"/{name} {args}" if args else f"/{name}"
            text, images = self.prepare_prompt(text)
        except RunFailure:
            if item is None:
                raise
            self.ack(item, False)
            return
        options = {"images": images} if images else {}
        if item:
            # Pi queues these during a run and starts a turn if a live message arrives at idle.
            options["streamingBehavior"] = "steer" if item["kind"] == "steer" else "followUp"
        self.stats_requested = False
        self.send("prompt", item, message=text, **options)

    def flush(self):
        if self.pending_text:
            text = "".join(self.pending_text)
            self.pending_text.clear()
            for start in range(0, len(text), 16000):
                self.emit("text", text[start:start + 16000])
                self.text_chunks += 1
        self.last_flush = time.monotonic()

    def update_status(self, status):
        if self.status != status:
            self.status = status
            self.emit("status", status)

    def retract_text(self, count):
        if count:
            self.emit("text_reset", str(count))

    def handle_event(self, record):
        kind = record["type"]
        if kind == "agent_start":
            self.running = True
        elif kind == "agent_settled":
            self.running = False
            self.last_completion = (0, 0)
            self.update_status("running")
            for dialog_id in tuple(self.dialogs):
                self.close_dialog(dialog_id)
            if record.get("aborted") or self.last_stop in ("error", "aborted"):
                raise RunFailure(tr("The model response was interrupted. Check the model connection and input limits."))
        elif kind == "auto_retry_start":
            self.update_status("retrying")
        elif kind == "compaction_start":
            self.update_status("compacting")
        elif kind == "compaction_end":
            # Never send summaries, retained messages or provider errors to the event log.
            result = record.get("result")
            state = ("aborted" if record.get("aborted") else
                     "completed" if isinstance(result, dict) else "failed")
            before = result.get("tokensBefore") if isinstance(result, dict) else None
            count = str(before) if type(before) is int and 0 <= before < 10**12 else ""
            self.emit("activity", f"compact {state} {count}")
            if record.get("willRetry"):
                # Overflow recovery can supersede a response that ended with `length`
                # and therefore looked complete when its message_end arrived.
                blocks, chunks = self.last_completion
                if blocks:
                    del self.answer[-blocks:]
                self.retract_text(chunks)
                self.last_completion = (0, 0)
            self.update_status("running")
        elif kind == "auto_retry_end":
            self.update_status("running")
        elif kind == "extension_ui_request":
            self.open_dialog(record)
        elif kind == "extension_error":
            self.emit("tool_error", record.get("error", ""))
        elif kind == "message_update":
            update = record.get("assistantMessageEvent", {})
            if update.get("type") == "text_delta":
                self.pending_text.append(update["delta"])
        elif kind == "message_end" and record["message"].get("role") == "assistant":
            message = record["message"]
            self.last_stop = message.get("stopReason")
            if self.last_stop in ("error", "aborted"):
                self.pending_text.clear()
                self.retract_text(self.text_chunks)
                self.last_completion = (0, 0)
            else:
                self.flush()
                blocks = text_content(message)
                self.answer.extend(blocks)
                self.last_completion = (len(blocks), self.text_chunks)
            self.text_chunks = 0
        elif kind == "tool_execution_start":
            self.flush()
            args = record.get("args") or {}
            self.tool_starts[record.get("toolCallId")] = time.monotonic()
            skill = re.search(r"/skills/([a-z0-9-]+)/SKILL\.md", str(args.get("path") or args.get("command") or ""))
            if skill and skill[1] not in self.used_skills:
                self.used_skills.add(skill[1])
                self.emit("activity", "skill " + skill[1])
            prefix = next((p for p in self.server_labels if record["toolName"].startswith(p)), None)
            if record["toolName"] == "a2a_message":
                key = args.get("agent")
                label = self.agent_labels.get(key) if isinstance(key, str) else None
                self.emit("tool", "a2a_message" + (" · " + label if label else ""))
            elif prefix:
                self.emit("tool", f"MCP · {self.server_labels[prefix]} · {record['toolName'][len(prefix):]}\n"
                          + json.dumps(masked(args), ensure_ascii=False)[:2000])
            else:
                self.emit("tool", record["toolName"] + " " + str(args.get("command") or args.get("path") or ""))
        elif kind == "tool_execution_end":
            self.sync_previews()
            body = "".join(text_content(record.get("result") or {}))
            self.emit("tool_error" if record.get("isError") else "output", body)
            started = self.tool_starts.pop(record.get("toolCallId"), None)
            if body and started is not None:
                self.emit("activity", f"elapsed {int((time.monotonic() - started) * 1000)}")

    def response(self, record, initial_prompt):
        request_id, command, item = self.request or (None, None, None)
        if record.get("id") != request_id or command is None:
            raise RunFailure(tr("The analysis agent exited unexpectedly. Check the worker CLI and extension settings."))
        self.request = None
        success = record["success"]
        if command == "get_session_stats":
            # This optional RPC is absent in some Pi versions. Keep only the
            # context estimate, never the session file, identifier or cost.
            data = record.get("data") if success else None
            usage = data.get("contextUsage") if isinstance(data, dict) else None
            if isinstance(usage, dict):
                tokens, window = usage.get("tokens"), usage.get("contextWindow")
                if (type(tokens) is int and 0 <= tokens < 10**12
                        and type(window) is int and 0 < window < 10**12):
                    self.emit("activity", f"context {tokens} {window}")
            return None
        if item:
            self.ack(item, success)
        elif not success:
            key = ("The model response was interrupted. Check the model connection and input limits."
                   if command == "prompt" else
                   "The analysis agent exited unexpectedly. Check the worker CLI and extension settings.")
            raise RunFailure(tr(key))
        data = record.get("data", {})
        if command == "get_commands":
            commands = [{"name": entry["name"], "description": entry.get("description") or "",
                         "source": entry["source"]} for entry in data["commands"]
                        if entry["source"] in ("extension", "prompt")]
            for entry in commands:
                self.commands.setdefault(entry["name"], entry["source"])
            self.call("/rpc/commands", {"commands": commands})
            self.prompt(initial_prompt)
        elif command == "prompt" and data.get("disposition") == "started":
            self.running = True
        elif command == "get_state":
            self.running = data["isStreaming"] or data["isCompacting"]
            if not self.running and data.get("pendingMessageCount"):
                raise RunFailure(tr("The analysis agent exited unexpectedly. Check the worker CLI and extension settings."))
            return data
        return None

    def run(self, command, cwd, env, initial_prompt, history):
        self.agent_labels = json.loads(env.get("TRACEPILOT_AGENTS", "{}"))
        self.server_labels = {server_prefix(key): label for key, label in json.loads(env.get("TRACEPILOT_SERVERS", "{}")).items()}
        with pi_process(command, cwd, env) as (self.stdin, output):
            self.send("get_commands")
            next_poll = time.monotonic()
            state = None
            while True:
                now = time.monotonic()
                if now >= next_poll:
                    self.poll()
                    next_poll = time.monotonic() + 0.5
                if self.request is None and self.status != "compacting":
                    if self.inputs:
                        state = None
                        item = self.inputs.popleft()
                        self.prompt(item["text"], item)
                    elif not self.running and not self.dialogs and output.empty():
                        if not self.stats_requested:
                            self.stats_requested = True
                            self.send("get_session_stats")
                        elif state is None:
                            self.send("get_state")
                        elif json.loads(self.call("/rpc/input/settle", {}))["closed"]:
                            break
                        else:
                            next_poll = time.monotonic()
                if self.pending_text and now - self.last_flush >= 0.35:
                    self.flush()
                try:
                    record = output.get(timeout=max(0, min(0.35, next_poll - time.monotonic())))
                except Empty:
                    continue
                if isinstance(record, Exception):
                    raise record
                if record is None:
                    raise RunFailure(tr("The analysis agent exited unexpectedly. Check the worker CLI and extension settings."))
                if record["type"] == "response":
                    state = self.response(record, initial_prompt)
                else:
                    state = None
                    self.handle_event(record)

        checkpoint = Path(state.get("sessionFile", ""))
        if checkpoint.is_absolute() and checkpoint.resolve().is_relative_to(history.parent) and checkpoint.is_file():
            return checkpoint
        if not history.exists():
            # Pi persists new session files only once a model turn takes place. A handled
            # extension command may complete without one, so create a resumable header.
            header = {"type": "session", "version": 3, "id": state["sessionId"],
                      "timestamp": datetime.now(timezone.utc).isoformat(), "cwd": str(cwd)}
            history.write_text(json.dumps(header) + "\n", encoding="utf-8")
        return history

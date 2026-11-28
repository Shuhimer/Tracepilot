#!/usr/bin/env python3
"""Run one local Codex leaf worker using the repository's native role config."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shlex
import signal
import subprocess
import sys
import tomllib


REPO_ROOT = Path(__file__).resolve().parents[1]
ROLES = ("research", "implementation", "planning", "algorithms", "expert")
LEAF_INSTRUCTIONS = """This invocation is a leaf worker. Do not delegate, spawn agents,
invoke another developer harness or Codex worker, or create parallel writers.
Complete only the supplied task within the role and host permission restrictions.
Never request elevated permissions or bypass host sandbox restrictions."""


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(
        description="Run a single Codex role with its task read from standard input.",
        epilog=("Example: printf '%s\\n' 'Review the API changes' | "
                "python scripts/dev_harness.py research --dry-run. "
                "Role settings come from .codex/agents/ROLE.toml. "
                "The harness never launches parallel workers or relaxes host restrictions."),
    )
    result.add_argument("role", metavar="ROLE", choices=ROLES,
                        help="one of: %(choices)s")
    result.add_argument("--dry-run", action="store_true",
                        help="print the model, effort, sandbox and command without running Codex or printing the task")
    result.add_argument("--test-workspace", action="store_true",
                        help="research only: allow workspace writes for test/build files; host restrictions still apply")
    return result


def command_for(role: str, test_workspace: bool) -> tuple[list[str], dict[str, str]]:
    path = REPO_ROOT / ".codex" / "agents" / f"{role}.toml"
    with path.open("rb") as source:
        config = tomllib.load(source)
    required = ("name", "model", "model_reasoning_effort", "developer_instructions")
    for key in required:
        if not isinstance(config.get(key), str) or not config[key].strip():
            raise ValueError(f"{path}: {key} must be a nonempty string")
    if config["name"] != role or config.get("sandbox_mode") not in ("read-only", "workspace-write"):
        raise ValueError(f"{path}: invalid role name or sandbox_mode")
    sandbox = config["sandbox_mode"]
    if test_workspace:
        sandbox = "workspace-write"
    instructions = config["developer_instructions"] + "\n\n" + LEAF_INSTRUCTIONS
    # JSON string literals are also valid TOML basic strings. The task itself is
    # never placed in argv, shell text, logging, or config overrides.
    command = [
        "codex", "exec", "--cd", str(REPO_ROOT),
        "--model", config["model"], "--sandbox", sandbox,
        "-c", "model_reasoning_effort=" + json.dumps(config["model_reasoning_effort"], ensure_ascii=False),
        "-c", "developer_instructions=" + json.dumps(instructions, ensure_ascii=False),
        "-c", "features.multi_agent=false",
        "-c", "features.multi_agent_v2=false",
        "-",
    ]
    return command, {"model": config["model"], "effort": config["model_reasoning_effort"], "sandbox": sandbox}


def main() -> int:
    argument_parser = parser()
    args = argument_parser.parse_args()
    if os.environ.get("DEV_HARNESS_LEAF"):
        argument_parser.error("nested developer harness invocations are disabled for leaf workers")
    if args.test_workspace and args.role != "research":
        argument_parser.error("--test-workspace is only valid for the research role")
    try:
        command, settings = command_for(args.role, args.test_workspace)
    except (OSError, ValueError) as error:
        argument_parser.error(str(error))
    if args.dry_run:
        print(f"model: {settings['model']}\neffort: {settings['effort']}\nsandbox: {settings['sandbox']}")
        print("command: " + shlex.join(command))
        return 0
    task = sys.stdin.buffer.read()
    if not task.strip():
        argument_parser.error("provide a nonempty task on standard input")
    try:
        environment = os.environ.copy()
        environment["DEV_HARNESS_LEAF"] = "1"
        completed = subprocess.run(command, input=task, cwd=REPO_ROOT,
                                   env=environment, check=False)
    except FileNotFoundError:
        print("dev_harness: codex executable was not found on PATH", file=sys.stderr)
        return 127
    except OSError as error:
        print(f"dev_harness: could not run codex: {error}", file=sys.stderr)
        return 126
    if completed.returncode < 0:
        # Preserve signal termination as well as ordinary exit statuses.
        signum = -completed.returncode
        if signum not in (signal.SIGKILL, signal.SIGSTOP):
            signal.signal(signum, signal.SIG_DFL)
        os.kill(os.getpid(), signum)
    return completed.returncode


if __name__ == "__main__":
    raise SystemExit(main())

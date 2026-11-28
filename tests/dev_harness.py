"""Offline contract tests for the local developer role harness."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest


ROOT = Path(__file__).resolve().parents[1]
HARNESS = ROOT / "scripts" / "dev_harness.py"
ROLES = ("research", "implementation", "planning", "algorithms", "expert")
EXPECTED_MODELS = {
    "research": "gpt-6-luna",
    "implementation": "gpt-6.1-terra",
    "planning": "gpt-6.2-sol",
    "algorithms": "gpt-6.2-sol",
    "expert": "gpt-6.2-astra",
}


class DevHarnessTests(unittest.TestCase):
    def test_role_configuration_matches_model_tiers_and_medium_effort(self) -> None:
        for role, model in EXPECTED_MODELS.items():
            with self.subTest(role=role):
                path = ROOT / ".codex" / "agents" / f"{role}.toml"
                config = tomllib.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(config["name"], role)
                self.assertEqual(config["model"], model)
                self.assertEqual(config["model_reasoning_effort"], "medium")

    def test_coordinator_limits_and_leaf_guard(self) -> None:
        config = tomllib.loads((ROOT / ".codex/config.toml").read_text())
        self.assertEqual(config["agents"]["max_threads"], 4)
        self.assertEqual(config["agents"]["max_depth"], 1)
        result = self.run_harness("research", DEV_HARNESS_LEAF="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.capture.exists())

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="dev-harness-test-")
        self.addCleanup(self.temp.cleanup)
        self.tmp_path = Path(self.temp.name)
        self.bin_dir = self.tmp_path / "bin"
        self.bin_dir.mkdir()
        self.capture = self.tmp_path / "capture.json"
        self.codex = self.bin_dir / "codex"
        self.codex.write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, pathlib, sys\n"
            "pathlib.Path(os.environ['HARNESS_CAPTURE']).write_text(json.dumps({"
            "'argv': sys.argv[1:], 'stdin': sys.stdin.buffer.read().decode('utf-8'), "
            "'cwd': os.getcwd()}))\n"
            "raise SystemExit(int(os.environ.get('FAKE_CODEX_STATUS', '0')))\n",
            encoding="utf-8",
        )
        self.codex.chmod(0o755)
        self.env = os.environ.copy()
        self.env["PATH"] = str(self.bin_dir) + os.pathsep + self.env.get("PATH", "")
        self.env["HARNESS_CAPTURE"] = str(self.capture)

    def run_harness(self, *args: str, task: bytes = b"review safely\n", **env: str) -> subprocess.CompletedProcess[bytes]:
        child_env = self.env.copy()
        child_env.update(env)
        return subprocess.run(
            [sys.executable, str(HARNESS), *args], input=task,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=ROOT,
            env=child_env, timeout=15,
        )

    @staticmethod
    def captured_config(argv: list[str]) -> tuple[str, str, str]:
        model = argv[argv.index("--model") + 1]
        sandbox = argv[argv.index("--sandbox") + 1]
        overrides = [argv[i + 1] for i, value in enumerate(argv[:-1]) if value == "-c"]
        effort_override = next(item for item in overrides if item.startswith("model_reasoning_effort="))
        effort = json.loads(effort_override.split("=", 1)[1])
        return model, effort, sandbox

    def test_dry_run_reports_each_role_without_dispatching_or_showing_task(self) -> None:
        for role in ROLES:
            with self.subTest(role=role):
                config_path = ROOT / ".codex" / "agents" / f"{role}.toml"
                config = tomllib.loads(config_path.read_text(encoding="utf-8"))
                task = b"PRIVATE TASK CONTENT\n"
                result = self.run_harness(role, "--dry-run", task=task)
                output = result.stdout.decode()
                self.assertEqual(result.returncode, 0, result.stderr.decode())
                self.assertIn(f"model: {config['model']}", output)
                self.assertIn(f"effort: {config['model_reasoning_effort']}", output)
                self.assertIn("sandbox: ", output)
                self.assertNotIn("PRIVATE TASK CONTENT", output)
                self.assertFalse(self.capture.exists(), "dry-run must not invoke codex")

    def test_dispatch_passes_role_settings_and_stdin_as_literal_data(self) -> None:
        injection_target = self.tmp_path / "shell-was-used"
        task_text = f"inspect literal $(touch {injection_target}); `touch {injection_target}`\n"
        task = task_text.encode()
        for role in ROLES:
            with self.subTest(role=role):
                self.capture.unlink(missing_ok=True)
                result = self.run_harness(role, task=task)
                self.assertEqual(result.returncode, 0, result.stderr.decode())
                captured = json.loads(self.capture.read_text(encoding="utf-8"))
                self.assertEqual(captured["stdin"], task_text)
                self.assertEqual(captured["cwd"], str(ROOT))
                model, effort, sandbox = self.captured_config(captured["argv"])
                config = tomllib.loads((ROOT / ".codex" / "agents" / f"{role}.toml").read_text(encoding="utf-8"))
                self.assertEqual(model, config["model"])
                self.assertEqual(effort, config["model_reasoning_effort"])
                self.assertEqual(sandbox, "read-only" if role in ("research", "planning") else "workspace-write")
                self.assertIn("features.multi_agent=false", captured["argv"])
                self.assertIn("features.multi_agent_v2=false", captured["argv"])
                self.assertEqual(captured["argv"][-1], "-")
                self.assertFalse(injection_target.exists(), "task must never be interpreted by a shell")

    def test_test_workspace_override_is_research_only(self) -> None:
        result = self.run_harness("research", "--dry-run", "--test-workspace")
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertIn(b"sandbox: workspace-write", result.stdout)
        for role in ROLES:
            if role != "research":
                with self.subTest(role=role):
                    rejected = self.run_harness(role, "--dry-run", "--test-workspace")
                    self.assertNotEqual(rejected.returncode, 0)

    def test_dispatch_forwards_nonzero_codex_exit_status(self) -> None:
        result = self.run_harness("research", task=b"offline task", FAKE_CODEX_STATUS="37")
        self.assertEqual(result.returncode, 37)
        self.assertEqual(json.loads(self.capture.read_text())["stdin"], "offline task")


if __name__ == "__main__":
    unittest.main()

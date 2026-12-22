"""Check that mirror credentials reach BuildKit as secrets, not build arguments."""
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.launch import DEFAULT_PI_VERSION, ROOT, TEMPLATE, build_options, launch


class OfflineBuildTests(unittest.TestCase):
    def test_build_uses_secrets_and_base_images(self):
        with tempfile.TemporaryDirectory() as directory:
            pip = Path(directory) / "pip.conf"
            npm = Path(directory) / "npmrc"
            pip.write_text("private-password")
            npm.write_text("private-token")
            config = {"web_image": "web:test", "env": {"WORKER_IMAGE": "worker:test"},
                      "pi_version": "1.7.0", "build": {"pip_config_file": str(pip),
                      "npm_config_file": str(npm), "worker_base_image": "registry.local/node:22"}}
            with patch("scripts.launch.subprocess.run") as run:
                launch("build", config)
            builds = [call.args[0] for call in run.call_args_list if "build" in call.args[0]]
            self.assertEqual(len(builds), 2)
            for command in builds:
                self.assertIn("id=pip_config,src=" + str(pip), command)
                self.assertIn("id=npm_config,src=" + str(npm), command)
                self.assertNotIn("private-password", str(command))
                self.assertNotIn("private-token", str(command))
                self.assertIn("WORKER_BASE_IMAGE=registry.local/node:22", command)

    def test_pi_build_defaults_and_explicit_overrides(self):
        self.assertEqual(json.loads(TEMPLATE.read_text())["pi_version"], DEFAULT_PI_VERSION)
        self.assertIn(f"ARG PI_VERSION={DEFAULT_PI_VERSION}", (ROOT / "Dockerfile").read_text().splitlines())
        self.assertIn("requested=${PI_VERSION:-" + DEFAULT_PI_VERSION + "}",
                      (ROOT / "scripts/install-pi.sh").read_text().splitlines())

        for options, expected in (({}, DEFAULT_PI_VERSION), ({"pi_version": ""}, DEFAULT_PI_VERSION),
                                  ({"pi_version": "1.7.0"}, "1.7.0"), ({"pi_version": "latest"}, "latest")):
            with self.subTest(options=options), patch("scripts.launch.subprocess.run") as run:
                launch("build", {"web_image": "web:test", "env": {"WORKER_IMAGE": "worker:test"}, **options})
                command = next(call.args[0] for call in run.call_args_list if "worker" in call.args[0])
                self.assertIn("PI_VERSION=" + expected, command)
                self.assertEqual(any(arg.startswith("PI_CACHE_BUST=") for arg in command), expected == "latest")

    def test_invalid_build_configuration(self):
        for options in ({"unknown": "x"}, {"pip_config_file": "/missing"},
                        {"worker_base_image": "bad image"}, {"npm_config_file": "/bad,secret"}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                build_options({"build": options})
        self.assertEqual(build_options({}), [])

    def test_worker_image_has_every_file_it_uses(self):
        copied = set(re.findall(r"service/([a-z0-9_]+\.(?:py|js))", next(
            line for line in (ROOT / "Dockerfile").read_text().splitlines() if "service/worker.py" in line)))
        for name in sorted(item for item in copied if item.endswith(".py")):
            source = (ROOT / "service" / name).read_text()
            used = set(re.findall(r'with_name\("([a-z0-9_]+\.(?:py|js))"\)', source))
            used |= {module + ".py" for module in re.findall(r"^\s*from \.([a-z0-9_]+) import", source, re.MULTILINE)}
            used |= {module.strip() + ".py" for line in re.findall(r"^\s*from \. import (.+)$", source, re.MULTILINE)
                     for module in line.split(",")}
            # The diagnostics module also holds web routes, which import the database there.
            self.assertLessEqual(used - ({"db.py"} if name == "runtime_diagnostics.py" else set()), copied, name)


if __name__ == "__main__":
    unittest.main()

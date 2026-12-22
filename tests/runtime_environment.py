"""Exercise isolated agent package locations without a running service."""
import os
import subprocess
import shutil
import tempfile
import unittest
import zipfile
import hashlib
import http.server
import io
import json
import tarfile
import threading
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("RUN_URL", "http://localhost")
os.environ.setdefault("RUN_TOKEN", "test")
from service.worker import agent_environment, package_configuration, runtime_summary


class RuntimeEnvironmentTest(unittest.TestCase):
    def test_install_policy_summary_cache_and_archive(self):
        from service.worker import package_instructions, package_path, RunFailure
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "wheels").mkdir()
            (root / "npm-cache").mkdir()
            (root / "npm-cache" / "unused").touch()
            config = {"TRACEPILOT_NPM_CONFIG": "never use", "TRACEPILOT_PIP_POLICY": "standard"}
            with patch.dict(os.environ, config):
                env = agent_environment(root, root, profile={"pip_policy":"safe", "npm_policy":"blocked"})
            self.assertFalse((root / "cache/npm/unused").exists())
            self.assertIn(str(root / "wheels"), env["PIP_FIND_LINKS"])
            self.assertIn("pip · Safe / npm · Blocked", runtime_summary(env))
            guidance = package_instructions(env, root)
            self.assertIn("binary wheels", guidance)
            self.assertNotIn("--npm PROJECT_DIR", guidance)
            archive = root / "extension.tgz"
            archive.touch()
            with patch("service.worker.subprocess.run") as execute:
                with self.assertRaises(RunFailure):
                    package_path(archive, root / "target", env)
                execute.assert_not_called()
                self.assertEqual(package_path(root, root / "target", env), root)

    def test_environment_summary_redacts_secrets_and_detects_overrides(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "pip.conf"
            path.write_text("[global]\nindex-url=https://user:PRIVATE@mirror.invalid/simple/\ntimeout=17\n")
            env = agent_environment(temp)
            env.update(PIP_CONFIG_FILE=str(path), PIP_INDEX_URL="https://override.invalid/",
                       HTTPS_PROXY="http://PRIVATE@proxy.invalid/", RUN_TOKEN="PRIVATE")
            body = runtime_summary(env)
            self.assertIn("Index mismatch", body)
            self.assertIn("HTTPS_PROXY", body)
            self.assertNotIn("PRIVATE", body)
            self.assertNotIn(".invalid", body)
            env.update(PIP_CONFIG_FILE=os.devnull, PIP_NO_INDEX="1")
            self.assertIn("Disabled", runtime_summary(env))

    @unittest.skipUnless(shutil.which("npm"), "npm is unavailable")
    def test_npm_summary_redacts_registry_and_detects_override(self):
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp) / "custom.npmrc"
            config.write_text("registry=https://mirror.invalid/\n//mirror.invalid/:_authToken=PRIVATE\n")
            env = agent_environment(temp)
            env.update(NPM_CONFIG_USERCONFIG=str(config), NPM_CONFIG_REGISTRY="https://override.invalid/",
                       NPM_CONFIG_OFFLINE="false")
            body = runtime_summary(env)
            self.assertIn("Registry mismatch", body)
            self.assertNotIn(".invalid", body)
            self.assertNotIn("PRIVATE", body)
            config.unlink()
            self.assertIn("npm · File unreadable", runtime_summary(env))
            env["TRACEPILOT_NPM_CONFIG_MOUNTED"] = "1"
            with self.assertRaisesRegex(ValueError, "npm configuration"):
                package_configuration(env, Path(temp))
            env.update(TRACEPILOT_NPM_CONFIG_MOUNTED="1", TRACEPILOT_NPM_CONFIG="!disabled")
            self.assertIn("npm", package_configuration(env, Path(temp)))
            self.assertIn("npm · Disabled", runtime_summary(env))

    def test_mounted_pip_precedence_and_disabled_mode(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = root / 'pip.conf'
            env = {'PIP_CONFIG_FILE':str(config), 'PIP_INDEX_URL':'https://image.invalid/',
                   'PIP_CERT':'/ca.crt', 'PIP_TIMEOUT':'3', 'PIP_DEFAULT_TIMEOUT':'4'}
            config.write_text('[global]\ntimeout=17\n')
            package_configuration(env, root)
            self.assertEqual(env['PIP_TIMEOUT'], '3')  # No controller-selected mount.
            env['TRACEPILOT_PIP_CONFIG_MOUNTED'] = '1'
            package_configuration(env, root)
            self.assertEqual(env['PIP_INDEX_URL'], 'https://image.invalid/')
            self.assertEqual(env['PIP_CERT'], '/ca.crt')
            self.assertNotIn('PIP_TIMEOUT', env)
            self.assertNotIn('PIP_DEFAULT_TIMEOUT', env)
            config.unlink()
            env['TRACEPILOT_PIP_CONFIG_MOUNTED'] = '1'
            with self.assertRaisesRegex(ValueError, 'mounted pip.conf'):
                package_configuration(env, root)
            env.update(TRACEPILOT_PIP_CONFIG_MOUNTED='1', TRACEPILOT_PIP_CONFIG='!disabled')
            self.assertEqual(package_configuration(env, root), {'pip'})
            self.assertEqual(env['PIP_NO_INDEX'], '1')
            self.assertEqual(env['PIP_CONFIG_FILE'], os.devnull)

    def test_cache_skipped_when_temporary_disk_has_insufficient_headroom(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            runtime, cache = root / "runtime", root / "shared" / "npm-cache"
            runtime.mkdir()
            cache.mkdir(parents=True)
            (cache / "entry").write_bytes(b"cached")
            with patch("service.worker.shutil.disk_usage", return_value=SimpleNamespace(free=256 * 1024 ** 2)):
                env = agent_environment(runtime, root / "shared")
            self.assertNotIn("NPM_CONFIG_PREFER_OFFLINE", env)
            self.assertFalse((runtime / "cache" / "npm").exists())

    def test_npm_can_install_offline_from_seeded_private_cache(self):
        if not shutil.which("npm"):
            self.skipTest("npm is unavailable")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            contents = b'{"name":"cache-test-pkg","version":"1.0.0","main":"index.js"}'
            archive = io.BytesIO()
            with tarfile.open(fileobj=archive, mode="w:gz") as tar:
                for name, data in (("package/package.json", contents), ("package/index.js", b"module.exports=23;")):
                    entry = tarfile.TarInfo(name)
                    entry.size = len(data)
                    tar.addfile(entry, io.BytesIO(data))
            tarball = archive.getvalue()

            class Registry(http.server.BaseHTTPRequestHandler):
                def do_GET(self):
                    if self.path.endswith(".tgz"):
                        data = tarball
                    else:
                        host = f"http://127.0.0.1:{self.server.server_port}"
                        data = json.dumps({"name":"cache-test-pkg", "dist-tags":{"latest":"1.0.0"},
                            "versions":{"1.0.0":{"name":"cache-test-pkg", "version":"1.0.0",
                                "dist":{"tarball":host + "/package.tgz", "shasum":hashlib.sha1(tarball).hexdigest()}}}}).encode()
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(data)
                def log_message(self, *_args):
                    pass

            try:
                server = http.server.HTTPServer(("127.0.0.1", 0), Registry)
            except PermissionError:
                self.skipTest("loopback sockets are unavailable in this environment")
            registry = f"http://127.0.0.1:{server.server_port}/"
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            shared = root / "shared"
            shared.mkdir()
            try:
                subprocess.run(["npm", "install", "--ignore-scripts", "--no-audit", "--no-fund", "--registry", registry,
                                "--cache", str(shared / "npm-cache"), "--prefix", str(root / "seed"), "cache-test-pkg@1.0.0"],
                               check=True, capture_output=True, timeout=60)
            finally:
                server.shutdown()
                server.server_close()
                thread.join()
            runtime = root / "runtime"
            runtime.mkdir()
            env = agent_environment(runtime, shared)
            subprocess.run(["npm", "install", "--offline", "--ignore-scripts", "--no-audit", "--no-fund", "--registry", registry,
                            "--prefix", str(root / "restored"), "cache-test-pkg@1.0.0"],
                           env=env, check=True, capture_output=True, timeout=60)
            self.assertTrue((root / "restored" / "node_modules" / "cache-test-pkg" / "index.js").is_file())

    def test_shared_wheelhouse_and_npm_cache_are_isolated(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            runtime, shared = root / "runtime", root / "shared"
            runtime.mkdir()
            wheels = shared / "wheels"
            wheels.mkdir(parents=True)
            with zipfile.ZipFile(wheels / "sharedtestpkg-1.0-py3-none-any.whl", "w") as wheel:
                wheel.writestr("sharedtestpkg.py", "value = 17\n")
                wheel.writestr("sharedtestpkg-1.0.dist-info/METADATA", "Metadata-Version: 2.1\nName: sharedtestpkg\nVersion: 1.0\n")
                wheel.writestr("sharedtestpkg-1.0.dist-info/WHEEL", "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
                wheel.writestr("sharedtestpkg-1.0.dist-info/RECORD", "")
            cache = shared / "npm-cache" / "_cacache"
            cache.mkdir(parents=True)
            (cache / "marker").write_text("shared")
            cache.chmod(0o555)
            env = agent_environment(runtime, shared)
            self.assertEqual(env["NPM_CONFIG_PREFER_OFFLINE"], "true")
            local_marker = runtime / "cache" / "npm" / "_cacache" / "marker"
            local_marker.write_text("private")
            self.assertEqual((cache / "marker").read_text(), "shared")
            subprocess.run(["python", "-m", "pip", "install", "--no-index", "sharedtestpkg==1.0"],
                           env=env, check=True, capture_output=True)
            result = subprocess.run(["python", "-c", "import sharedtestpkg; print(sharedtestpkg.value)"],
                                    env=env, check=True, text=True, capture_output=True)
            self.assertEqual(result.stdout.strip(), "17")

    def test_venv_inherits_image_packages_and_keeps_installs_private(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            image = root / "image-packages"
            image.mkdir()
            (image / "image_test_module.py").write_text("value = 42\n")
            runtime = root / "runtime"
            runtime.mkdir()
            with patch("service.worker.sysconfig.get_path", return_value=str(image)):
                env = agent_environment(runtime)
            result = subprocess.run(
                ["python", "-c", "import image_test_module, sys; print(image_test_module.value); print(sys.prefix)"],
                env=env, check=True, text=True, capture_output=True,
            )
            self.assertEqual(result.stdout.splitlines(), ["42", str(runtime / "venv")])
            self.assertEqual(env["NPM_CONFIG_PREFIX"], str(runtime / "npm"))
            self.assertEqual(env["NODE_PATH"].split(os.pathsep)[:2], [str(runtime / "npm-project" / "node_modules"), str(runtime / "npm" / "lib" / "node_modules")])
            self.assertEqual(env["NPM_CONFIG_CACHE"], str(runtime / "cache" / "npm"))
            self.assertEqual(env["PIP_CACHE_DIR"], str(runtime / "cache" / "pip"))
            subprocess.run(["python", "-m", "pip", "--version"], env=env, check=True, capture_output=True)
            if shutil.which("node"):
                module = runtime / "npm" / "lib" / "node_modules" / "runtime-test"
                module.mkdir(parents=True)
                (module / "index.js").write_text("module.exports = 42;\n")
                result = subprocess.run(["node", "-e", "console.log(require('runtime-test'))"],
                                        env=env, check=True, text=True, capture_output=True)
                self.assertEqual(result.stdout.strip(), "42")

    def test_npm_restore_ignores_scripts_and_keeps_files_outside_workspace(self):
        if not shutil.which("npm"):
            self.skipTest("npm is unavailable")
        helper = Path(__file__).resolve().parents[1] / "service" / "restore_dependencies.py"
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            workspace, runtime = root / "workspace", root / "runtime"
            workspace.mkdir()
            runtime.mkdir()
            (workspace / "package.json").write_text('{"name":"test","version":"1.0.0","scripts":{"postinstall":"exit 1"}}')
            (workspace / "package-lock.json").write_text('{"name":"test","version":"1.0.0","lockfileVersion":3,"packages":{"":{"name":"test","version":"1.0.0"}}}')
            env = {**os.environ, "TRACEPILOT_RUNTIME_DIR": str(runtime), "NPM_CONFIG_CACHE": str(root / "cache")}
            subprocess.run(["python", str(helper), "--npm", str(workspace)], env=env, cwd=workspace, check=True, capture_output=True)
            self.assertFalse((workspace / "node_modules").exists())
            self.assertTrue((runtime / "npm-project" / "package-lock.json").exists())

    def test_python_restore_rejects_requirements_directives(self):
        from service.restore_dependencies import restore_python
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "requirements.txt"
            for requirement in ("--no-binary=:all:", "-r extra.txt", "thing @ git+https://example.com/repo", "./local.tar.gz"):
                path.write_text(requirement)
                with self.assertRaises(ValueError):
                    restore_python(path)


if __name__ == "__main__":
    unittest.main()

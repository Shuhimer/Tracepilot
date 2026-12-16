"""Runtime registry diagnostics use isolated job configuration and safe arguments."""
import os
import socket
import ssl
import urllib.error
import unittest
import tempfile
import subprocess
import zipfile
from pathlib import Path
from unittest.mock import patch
os.environ.setdefault("RUN_URL", "http://localhost")
os.environ.setdefault("RUN_TOKEN", "test")
from service import controller, runtime_diagnostics, runtime_registries


class DiagnosticTest(unittest.TestCase):
    def test_invalid_settings_cannot_become_registry_files(self):
        pip = '[global]\nindex-url=https://mirror.local/simple/'
        npm = 'registry=https://mirror.local/npm/'
        for kind, value in [
                ('pip', pip + '\nextra-index-url=https://second.local/'),
                ('pip', pip + '\ntrusted-host=mirror.local'),
                ('pip', pip + '\n# secret\x00'),
                ('pip', pip + '\nindex-url=https://second.local/'),
                ('pip', pip + '\ntimeout=600000'),
                ('npm', npm + '\n//mirror.local/:_authToken=hidden'),
                ('npm', npm + '\nstrict-ssl=false'),
                ('npm', npm + '\n@private:registry=https://other.local/'),
                ('npm', npm + '?token=hidden'),
                ('npm', 'registry=https://name:pass@mirror.local/'),
                ('npm', 'registry=https://mirror.local/#fragment'),
                ('npm', 'registry=ftp://mirror.local/'),
                ('npm', 'registry=http://user:pass@mirror.local/'),
                ('pip', '[global]\nindex-url=http://mirror.local/simple/\ntrusted-host=other.local'),
                ('npm', 'registry=https://mirror.local/../other'),
                ('npm', 'registry=https://mirror.local/${TOKEN}')]:
            with self.subTest(kind=kind, value=value), self.assertRaises(runtime_registries.RegistryError):
                runtime_registries.validate_registry({'kind':kind, 'alias':'main', 'content':value})

    def test_http_trusted_host_matches_and_uses_identical_files(self):
        from service.worker import package_configuration
        content = '[global]\nindex-url=http://mirror.local:8081/simple/\ntimeout=9\ntrusted-host='
        for invalid in ('mirror.local:80', 'mirror.local other', '*', ''):
            with self.assertRaises(runtime_registries.RegistryError):
                runtime_registries.validate_content('pip', content + invalid)
        files = set()
        for host in ('mirror.local', 'MIRROR.LOCAL:8081'):
            for probe in (False, True):
                env = {'TRACEPILOT_PIP_CONFIG': content + host}
                candidate = {'kind':'pip', 'content':content + host} if probe else None
                with tempfile.TemporaryDirectory() as directory:
                    package_configuration(env, Path(directory), candidate)
                    files.add(Path(env['PIP_CONFIG_FILE']).read_text())
                    self.assertEqual(env['PIP_TRUSTED_HOST'], 'mirror.local:8081')
        self.assertEqual(len(files), 1)
        self.assertIn('timeout = 9', files.pop())

    def test_metadata_failure_stops_before_install(self):
        for reason, code in [(socket.gaierror(), 'dns'), (ssl.SSLError(), 'tls'),
                             (ConnectionRefusedError(), 'network')]:
            events = []
            with patch('service.worker.agent_environment', return_value={'PIP_INDEX_URL':'https://mirror.local/simple'}), \
                    patch('urllib.request.urlopen', side_effect=urllib.error.URLError(reason)) as get, \
                    patch('subprocess.run') as install:
                with self.assertRaises(runtime_diagnostics.RegistryCheckError):
                    runtime_diagnostics.run({'registry':{'kind':'pip'}, 'pip_package':'Test_Pkg'},
                                            emit=lambda *item: events.append(item))
                self.assertEqual(events[-1], ('registry', code))
                self.assertEqual(get.call_args.args[0].full_url, 'https://mirror.local/simple/test-pkg/')
                install.assert_not_called()

    def test_metadata_timeout_leaves_time_for_real_installer(self):
        for error, status in [(urllib.error.URLError(TimeoutError()), 'timeout'),
                              (urllib.error.HTTPError('url', 408, '', {}, None), 'http408'),
                              (urllib.error.HTTPError('url', 504, '', {}, None), 'http504')]:
            for failed in (False, True):
                events = []
                config = {'registry':{'kind':'pip'}, 'pip_package':'Test_Pkg'}
                env = {'PIP_INDEX_URL':'https://mirror.local/simple', 'PIP_CONFIG_FILE':'/tmp/pip.conf'}
                with patch('service.worker.agent_environment', return_value=env), \
                        patch('urllib.request.urlopen', side_effect=error) as get, \
                        patch('subprocess.run') as install:
                    def probe():
                        runtime_diagnostics.run(config, emit=lambda *item: events.append(item), timeout=15)
                    if failed:
                        install.side_effect = subprocess.TimeoutExpired('pip', 1)
                        with self.assertRaises(subprocess.TimeoutExpired):
                            probe()
                    else:
                        probe()
                    self.assertLessEqual(get.call_args.kwargs['timeout'], 2)
                    self.assertEqual(events[-3:], [('registry', status), ('python','running'),
                                                   ('python','timeout' if failed else 'passed')])
                    install.assert_called_once()
                    self.assertEqual(install.call_args.kwargs['env']['PIP_CONFIG_FILE'], '/tmp/pip.conf')
                    self.assertGreater(install.call_args.kwargs['timeout'], get.call_args.kwargs['timeout'])

    def test_wall_clock_limit_covers_stalled_resolver(self):
        import threading
        release = threading.Event()
        try:
            with patch.object(runtime_diagnostics, 'check_metadata', side_effect=lambda *args: release.wait(2)):
                with self.assertRaisesRegex(runtime_diagnostics.RegistryCheckError, 'timeout'):
                    runtime_diagnostics.bounded_metadata('pip', 'pkg', {}, 0.25)
        finally:
            release.set()

    def test_http_trust_scoped_to_configured_pip_index(self):
        from service.worker import package_configuration
        for url, authority in [('http://mirror.local/simple/', 'mirror.local:80'),
                               ('http://10.0.0.2:8081/simple/', '10.0.0.2:8081'),
                               ('https://mirror.local/simple/', None)]:
            for probe in (True, False):
                content = '[global]\nindex-url = ' + url
                candidate = {'kind':'pip', 'alias':'test', 'content':content} if probe else None
                env = {'PIP_TRUSTED_HOST':'unrelated.local', 'TRACEPILOT_PIP_CONFIG':content,
                       'TRACEPILOT_NPM_CONFIG':'registry=http://mirror.local:4873/'}
                with tempfile.TemporaryDirectory() as directory:
                    package_configuration(env, Path(directory), candidate)
                    self.assertEqual(env.get('PIP_TRUSTED_HOST'), authority)
                    self.assertEqual(env['PIP_INDEX_URL'], f'http://{authority}/simple/' if authority else url)
                    if not probe:
                        self.assertEqual(env['NPM_CONFIG_REGISTRY'], 'http://mirror.local:4873/')

    def test_files_and_disabled_modes_override_deployment_settings(self):
        from service.worker import package_configuration
        pip = '[global]\nindex-url = https://mirror.local/simple/\ntimeout = 45'
        npm = 'registry=https://mirror.local/npm/\nstrict-ssl=true\naudit=false'
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env = {**os.environ, 'TRACEPILOT_PIP_CONFIG': pip, 'TRACEPILOT_NPM_CONFIG': npm,
                   'PIP_INDEX_URL': 'https://wrong.local/', 'PIP_EXTRA_INDEX_URL': 'https://fallback.local/',
                   'NPM_CONFIG_REGISTRY': 'https://wrong.local/', 'HOME':directory}
            self.assertEqual(package_configuration(env, root), set())
            for key, expected in [('PIP_CONFIG_FILE', pip), ('NPM_CONFIG_USERCONFIG', npm)]:
                self.assertTrue(Path(env[key]).read_text().startswith(expected))
                self.assertEqual(Path(env[key]).stat().st_mode & 0o777, 0o600)
            self.assertNotIn('PIP_EXTRA_INDEX_URL', env)
            self.assertEqual(env['PIP_INDEX_URL'], 'https://mirror.local/simple/')
            self.assertEqual(env['NPM_CONFIG_REGISTRY'], 'https://mirror.local/npm/')
            global_config = Path(env['NPM_CONFIG_GLOBALCONFIG'])
            self.assertEqual(global_config.parent, root)
            self.assertEqual(global_config.read_bytes(), b'')
            self.assertEqual(global_config.stat().st_mode & 0o777, 0o600)
            env.update(TRACEPILOT_PIP_CONFIG='!disabled', TRACEPILOT_NPM_CONFIG='!disabled')
            self.assertEqual(package_configuration(env, root), {'pip', 'npm'})
            self.assertEqual(env['PIP_NO_INDEX'], '1')
            self.assertEqual(env['NPM_CONFIG_OFFLINE'], 'true')
            self.assertNotIn('NPM_CONFIG_GLOBALCONFIG', env)
            self.assertNotIn('NPM_CONFIG_REGISTRY', env)
            self.assertNotIn('PIP_INDEX_URL', env)

    def test_candidate_uses_only_its_config_and_fresh_cache(self):
        from service.worker import package_configuration
        def prepare(directory, timeout, candidate):
            env = {'PIP_EXTRA_INDEX_URL':'https://wrong.local/', 'PIP_FIND_LINKS':'/cached',
                   'NPM_CONFIG_OFFLINE':'true', 'PIP_CERT':'/internal-ca'}
            package_configuration(env, Path(directory), candidate)
            if candidate['kind'] == 'npm':
                self.assertEqual(Path(env['NPM_CONFIG_GLOBALCONFIG']).read_bytes(), b'')
            return env
        for kind, content in [('pip', '[global]\nindex-url=https://mirror.local/'),
                              ('npm', 'registry=https://mirror.local/')]:
            candidate = {'kind':kind, 'alias':'team', 'content':content}
            with patch('service.worker.agent_environment', side_effect=prepare), \
                 patch('service.runtime_diagnostics.check_metadata'), patch('service.runtime_diagnostics.subprocess.run') as run:
                runtime_diagnostics.run({'registry':candidate, kind + '_package':'example'})
                command = run.call_args.args[0]
                env = run.call_args.kwargs['env']
                self.assertNotIn('PIP_EXTRA_INDEX_URL', env)
                self.assertNotIn('PIP_FIND_LINKS', env)
                self.assertEqual(env['PIP_CERT'], '/internal-ca')
                if kind == 'pip':
                    self.assertEqual(Path(env['PIP_CONFIG_FILE']).name, 'pip.conf')
                    self.assertEqual(env['PIP_INDEX_URL'], 'https://mirror.local/')
                    self.assertIn('--no-cache-dir', command)
                    self.assertIn('--only-binary=:all:', command)
                else:
                    self.assertEqual(env['NPM_CONFIG_REGISTRY'], 'https://mirror.local/')
                    self.assertNotIn('NPM_CONFIG_OFFLINE', env)
                    self.assertIn('--no-update-notifier', command)
                    self.assertIn('--cache', command)
                    self.assertIn('--ignore-scripts', command)

    def test_install_failures_only_report_safe_categories(self):
        for message, category in (
            (b'ValueError: check_hostname requires server_hostname', 'tls'),
            (b'certificate verify failed: no matching distribution', 'tls'),
            (b'Read timed out. No matching distribution found', 'timeout'),
            (b'npm ERR! code ETIMEDOUT', 'timeout'),
            (b'npm error network timeout at: http://mirror.invalid/pkg.tgz', 'timeout'),
            (b'getaddrinfo ENOTFOUND', 'dns'), (b'ECONNREFUSED', 'network'),
            (b'npm ERR! code E403', 'access'), (b'No matching distribution', 'missing'),
            (b'other', 'failed')
        ):
            def fail(command, **options):
                options['stdout'].write(message + b' secret')
                raise subprocess.CalledProcessError(1, command)
            events = []
            with patch('service.worker.agent_environment', return_value={}), patch(
                    'service.runtime_diagnostics.subprocess.run', side_effect=fail):
                with self.assertRaises(subprocess.CalledProcessError):
                    runtime_diagnostics.run({'pip_package':'test'}, emit=lambda *item: events.append(item))
            self.assertEqual(events[-1], ('python', category))

    def test_package_names(self):
        self.assertTrue(runtime_diagnostics.NAME.fullmatch('numpy'))
        self.assertFalse(runtime_diagnostics.NAME.fullmatch('--index-url'))
        self.assertTrue(runtime_diagnostics.NPM_NAME.fullmatch('@team/package'))
        self.assertFalse(runtime_diagnostics.NPM_NAME.fullmatch('package;evil'))

    def test_worker_suppresses_output(self):
        with patch('service.worker.agent_environment', return_value=dict(os.environ)), patch('service.runtime_diagnostics.subprocess.run') as run:
            runtime_diagnostics.run({'pip_package': 'numpy', 'npm_package': '@team/pkg'})
        self.assertEqual(run.call_count, 2)
        self.assertEqual(run.call_args_list[0].args[0][-1], 'numpy')
        self.assertEqual(run.call_args_list[1].args[0][-1], '@team/pkg')
        self.assertIn('--ignore-scripts', run.call_args_list[1].args[0])
        self.assertIn('install', run.call_args_list[0].args[0])
        self.assertTrue(all(call.kwargs['check'] for call in run.call_args_list))

    def test_reports_only_stage_and_safe_outcome_on_failure(self):
        events = []
        with patch('service.worker.agent_environment', return_value=dict(os.environ)), \
             patch('service.runtime_diagnostics.subprocess.run', side_effect=subprocess.CalledProcessError(1, 'secret-command', stderr='secret')):
            with self.assertRaises(subprocess.CalledProcessError):
                runtime_diagnostics.run({'pip_package':'test'}, emit=lambda *item: events.append(item), timeout=30)
        self.assertEqual(events, [('environment','running'),('environment','passed'),('python','running'),('python','failed')])

    def test_timeout_stage_is_reported(self):
        events = []
        with patch('service.worker.agent_environment', return_value=dict(os.environ)), \
             patch('service.runtime_diagnostics.subprocess.run', side_effect=subprocess.TimeoutExpired('cmd', 1)):
            with self.assertRaises(subprocess.TimeoutExpired):
                runtime_diagnostics.run({'npm_package':'test'}, emit=lambda *item: events.append(item), timeout=10)
        self.assertEqual(events[-1], ('npm','timeout'))

    def test_real_pip_install_from_shared_wheelhouse(self):
        from service import worker
        with tempfile.TemporaryDirectory() as temp:
            wheels = Path(temp) / 'wheels'
            wheels.mkdir()
            with zipfile.ZipFile(wheels / 'diagnostictest-1.0-py3-none-any.whl', 'w') as wheel:
                wheel.writestr('diagnostictest.py', 'value = 7\n')
                wheel.writestr('diagnostictest-1.0.dist-info/METADATA', 'Metadata-Version: 2.1\nName: diagnostictest\nVersion: 1.0\n')
                wheel.writestr('diagnostictest-1.0.dist-info/WHEEL', 'Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n')
                wheel.writestr('diagnostictest-1.0.dist-info/RECORD', '')
            real_environment = worker.agent_environment
            with patch.dict(os.environ, {'PIP_NO_INDEX':'1'}), patch.object(worker, 'agent_environment', side_effect=lambda directory, timeout=120: real_environment(directory, Path(temp), timeout=timeout)):
                runtime_diagnostics.run({'pip_package':'diagnostictest'})

    def test_probe_mounts_same_registry_configuration(self):
        jobs = []
        class Batch:
            def create_namespaced_job(self, namespace, body, _request_timeout):
                jobs.append(body)
        env = {'INTERNAL_URL':'http://web', 'MODEL_ID':'model', 'WORKER_IMAGE':'image',
               'RUNTIME_CLASS':'', 'RUNTIME_PIP_CONFIG_MAP':'pip', 'RUNTIME_NPM_CONFIG_MAP':'npm',
               'RUNTIME_PACKAGE_CACHE_PVC':'cache', 'RUNTIME_IMAGE_CATALOG_JSON':'{"large":"registry/worker:large"}'}
        with patch.dict(os.environ, env, clear=True), patch.object(controller, 'token', return_value='token'):
            controller.schedule(None, Batch(), {'id':'abc', 'kind':'runtime'}, probe=True,
                                profile={'id':'large','cpu_millis':2000,'memory_mib':4096,'temporary_mib':2048,'timeout_seconds':900})
        pod = jobs[0]['spec']['template']['spec']
        self.assertEqual(pod['containers'][0]['command'], ['python', '-m', 'service.runtime_diagnostics'])
        self.assertEqual({v['name'] for v in pod['volumes']}, {'workspace', 'tmp', 'pip-config', 'npm-config', 'package-cache'})
        self.assertEqual(pod['containers'][0]['image'], 'registry/worker:large')
        self.assertIn({'name':'RUNTIME_PROBE_TIMEOUT','value':'60'}, pod['containers'][0]['env'])
        self.assertEqual(pod['containers'][0]['resources']['limits']['memory'], '4096Mi')
        self.assertTrue(next(v for v in pod['volumes'] if v['name'] == 'package-cache')['persistentVolumeClaim']['readOnly'])

if __name__ == '__main__':
    unittest.main()

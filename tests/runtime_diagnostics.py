"""Runtime registry diagnostics use isolated job configuration and safe arguments."""
import os
import unittest
import tempfile
import subprocess
import zipfile
from pathlib import Path
from unittest.mock import patch
os.environ.setdefault("RUN_URL", "http://localhost")
os.environ.setdefault("RUN_TOKEN", "test")
from service import controller, runtime_diagnostics


class DiagnosticTest(unittest.TestCase):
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

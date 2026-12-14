"""Verify optional operator configuration reaches analysis Jobs only."""
import os
import unittest
from unittest.mock import patch

from service import controller


class RuntimeConfigTests(unittest.TestCase):
    def test_operator_image_catalog(self):
        with patch.dict(os.environ, {'WORKER_IMAGE': 'default', 'RUNTIME_IMAGE_CATALOG_JSON': '{"analysis":"internal/worker@sha256:123"}'}, clear=True):
            self.assertEqual(controller.worker_image({'id': 'analysis', 'image': 'attacker'}), 'internal/worker@sha256:123')
            self.assertEqual(controller.worker_image({'id': 'unknown', 'image': 'attacker'}), 'default')
            self.assertEqual(controller.worker_image(None), 'default')
        for raw in ('[]', '{"analysis":"image with spaces"}', '{"analysis":5}'):
            with patch.dict(os.environ, {'WORKER_IMAGE': 'default', 'RUNTIME_IMAGE_CATALOG_JSON': raw}, clear=True):
                with self.assertRaises(ValueError): controller.worker_image({'id':'analysis'})

    def test_operator_package_cache_is_read_only_and_not_mounted_in_probes(self):
        settings = {'INTERNAL_URL': 'http://web', 'MODEL_ID': 'model', 'WORKER_IMAGE': 'image',
                    'RUNTIME_CLASS': '', 'S3_BUCKET': 'bucket', 'RUNTIME_PACKAGE_CACHE_PVC': 'verified-packages'}
        with patch.dict(os.environ, settings, clear=True):
            pod = self.schedule()
            volume = next(v for v in pod['volumes'] if v['name'] == 'package-cache')
            self.assertEqual(volume['persistentVolumeClaim'], {'claimName': 'verified-packages', 'readOnly': True})
            mount = next(v for v in pod['containers'][0]['volumeMounts'] if v['name'] == 'package-cache')
            self.assertEqual(mount['mountPath'], '/opt/tracepilot/package-cache')
            self.assertTrue(mount['readOnly'])
            probe = self.schedule(probe=True)
            self.assertNotIn('package-cache', {v['name'] for v in probe['volumes']})

    def test_operator_environment_has_lower_precedence_than_explicit_values(self):
        settings = {'INTERNAL_URL': 'http://web', 'MODEL_ID': 'model', 'WORKER_IMAGE': 'image',
                    'RUNTIME_CLASS': '', 'S3_BUCKET': 'bucket', 'RUNTIME_ENV_CONFIG_MAP': 'runtime-env'}
        with patch.dict(os.environ, settings, clear=True):
            container = self.schedule()['containers'][0]
            self.assertEqual(container['envFrom'], [{'configMapRef': {'name': 'runtime-env'}}])
            self.assertIn('RUN_TOKEN', {e['name'] for e in container['env']})
            self.assertNotIn('envFrom', self.schedule(probe=True)['containers'][0])

    def schedule(self, probe=False, profile=None, kind=None):
        created = []
        class Batch:
            @staticmethod
            def create_namespaced_job(namespace, body, _request_timeout):
                created.append(body)
        with patch.object(controller, 'token', return_value='test-token'):
            controller.schedule(None, Batch(), {'id': '123', 'kind': kind}, probe=probe, profile=profile)
        return created[0]['spec']['template']['spec']

    def test_temp_limit_environment_follows_profile(self):
        settings = {'INTERNAL_URL': 'http://web', 'MODEL_ID': 'model', 'WORKER_IMAGE': 'image',
                    'RUNTIME_CLASS': '', 'S3_BUCKET': 'bucket'}
        profile = {'id': 'a', 'cpu_millis': 1000, 'memory_mib': 1024, 'temporary_mib': 2048, 'timeout_seconds': 60}
        with patch.dict(os.environ, settings, clear=True):
            for selected, expected in ((None, '512'), (profile, '2048')):
                env = {e['name']: e.get('value') for e in self.schedule(profile=selected)['containers'][0]['env']}
                self.assertEqual(env['TRACEPILOT_TEMPORARY_MIB'], expected)
            env = {e['name']: e.get('value') for e in self.schedule(probe=True)['containers'][0]['env']}
            self.assertNotIn('TRACEPILOT_TEMPORARY_MIB', env)
            for selected, expected in ((None, '512'), (profile, '2048')):
                env = {e['name']: e.get('value') for e in self.schedule(probe=True, kind='runtime', profile=selected)['containers'][0]['env']}
                self.assertEqual(env['TRACEPILOT_TEMPORARY_MIB'], expected)

    def test_mounts_and_default(self):
        required = {'INTERNAL_URL': 'http://web', 'MODEL_ID': 'model', 'WORKER_IMAGE': 'image', 'RUNTIME_CLASS': '', 'S3_BUCKET': 'bucket'}
        with patch.dict(os.environ, required, clear=True):
            pod = self.schedule()
            self.assertEqual({v['name'] for v in pod['volumes']}, {'workspace', 'tmp'})
        with patch.dict(os.environ, {**required, 'RUNTIME_PIP_CONFIG_MAP': 'pip', 'RUNTIME_NPM_CONFIG_MAP': 'npm', 'RUNTIME_CA_CONFIG_MAP': 'ca'}, clear=True):
            pod = self.schedule()
            container = pod['containers'][0]
            self.assertEqual({v['name'] for v in pod['volumes']}, {'workspace', 'tmp', 'pip-config', 'npm-config', 'runtime-ca'})
            env = {item['name']: item.get('value') for item in container['env']}
            self.assertEqual(env['PIP_CONFIG_FILE'], '/etc/tracepilot/pip.conf')
            self.assertEqual(env['NPM_CONFIG_USERCONFIG'], '/etc/tracepilot/npmrc')
            self.assertEqual(env['NODE_EXTRA_CA_CERTS'], '/etc/tracepilot/ca-bundle.crt')
            self.assertTrue(all(m.get('readOnly') for m in container['volumeMounts'][2:]))
            probe = self.schedule(probe=True)
            self.assertEqual({v['name'] for v in probe['volumes']}, {'workspace', 'tmp'})

if __name__ == '__main__':
    unittest.main()

"""Verify optional operator configuration reaches analysis Jobs only."""
import os
import unittest
from unittest.mock import patch

from service import controller


class RuntimeConfigTests(unittest.TestCase):
    def test_install_policy_isolation(self):
        settings = {'INTERNAL_URL':'http://web', 'MODEL_ID':'model', 'WORKER_IMAGE':'image',
                    'RUNTIME_CLASS':'', 'S3_BUCKET':'bucket', 'RUNTIME_PIP_CONFIG_MAP':'pip',
                    'RUNTIME_NPM_CONFIG_MAP':'npm', 'RUNTIME_PACKAGE_CACHE_PVC':'cache'}
        profile = dict(id='data', cpu_millis=1000, memory_mib=1024, temporary_mib=2048, timeout_seconds=60,
                       pip_policy='safe', npm_policy='blocked', npm_registry_content='private registry data')
        with patch.dict(os.environ, settings, clear=True):
            for probe in (False, True):
                pod = self.schedule(profile=profile, probe=probe, kind='runtime')
                env = {v['name']:v.get('value') for v in pod['containers'][0]['env']}
                self.assertEqual(env['TRACEPILOT_PIP_POLICY'], 'safe')
                self.assertEqual(env['TRACEPILOT_NPM_POLICY'], 'blocked')
                self.assertIn('PIP_CONFIG_FILE', env)
                self.assertNotIn('NPM_CONFIG_USERCONFIG', env)
                self.assertNotIn('private registry data', str(pod))
            pod = self.schedule(profile={**profile, 'pip_policy':'blocked'})
            self.assertEqual({v['name'] for v in pod['volumes']}, {'workspace', 'tmp'})
            with self.assertRaises(controller.RegistryError):
                self.schedule(profile={**profile, 'pip_policy':'typo'})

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

    def test_profile_registry_aliases_are_resolved_before_scheduling(self):
        settings = {'INTERNAL_URL': 'http://web', 'MODEL_ID': 'model', 'WORKER_IMAGE': 'image',
                    'RUNTIME_CLASS': '', 'S3_BUCKET': 'bucket', 'RUNTIME_PIP_CONFIG_MAP': 'global-pip',
                    'RUNTIME_NPM_CONFIG_MAP': 'global-npm', 'RUNTIME_CA_CONFIG_MAP': 'shared-ca',
                    'RUNTIME_REGISTRIES_JSON': '{"pip":{"science":"approved-pip"},"npm":{"ui":"approved-npm"}}'}
        profile = {'id': 'a', 'cpu_millis': 1000, 'memory_mib': 1024, 'temporary_mib': 2048,
                   'timeout_seconds': 60, 'pip_registry': 'science', 'npm_registry': 'ui'}

        def names(pod):
            return {v['configMap']['name'] for v in pod['volumes'] if 'configMap' in v}

        with patch.dict(os.environ, settings, clear=True):
            for probe in (False, True):
                pod = self.schedule(probe=probe, profile=profile, kind='runtime')
                self.assertEqual(names(pod), {'approved-pip', 'approved-npm', 'shared-ca'})
            self.assertEqual(names(self.schedule(profile={**profile, 'npm_registry': ''})),
                             {'approved-pip', 'global-npm', 'shared-ca'})
            for invalid in ('removed', 'ui', 'approved-pip'):
                with self.assertRaises(controller.RegistryError):
                    self.schedule(profile={**profile, 'pip_registry': invalid})
            self.assertFalse(names(self.schedule(probe=True, kind='servers')))

    def test_saved_registry_contents_and_disabled_settings_skip_site_mounts(self):
        settings = {'INTERNAL_URL':'http://web', 'MODEL_ID':'model', 'WORKER_IMAGE':'image',
                    'RUNTIME_CLASS':'', 'S3_BUCKET':'bucket', 'RUNTIME_PIP_CONFIG_MAP':'pip',
                    'RUNTIME_NPM_CONFIG_MAP':'npm', 'RUNTIME_PACKAGE_CACHE_PVC':'cache'}
        profile = {'id':'data', 'cpu_millis':1000, 'memory_mib':1024, 'temporary_mib':2048,
                   'timeout_seconds':60, 'pip_registry':'science', 'npm_registry':'ui',
                   'pip_registry_content':'[global]\nindex-url=https://mirror.local/simple/',
                   'npm_registry_content':'registry=https://mirror.local/npm/'}
        with patch.dict(os.environ, settings, clear=True):
            for probe in (False, True):
                pod = self.schedule(probe=probe, kind='runtime', profile=profile)
                env = {e['name']:e.get('value') for e in pod['containers'][0]['env']}
                self.assertEqual(env['TRACEPILOT_PIP_CONFIG'], profile['pip_registry_content'])
                self.assertEqual(env['TRACEPILOT_NPM_CONFIG'], profile['npm_registry_content'])
                self.assertFalse(any('configMap' in v for v in pod['volumes']))
            pod = self.schedule(profile={**profile, 'pip_registry':'!disabled', 'npm_registry':'!disabled'})
            env = {e['name']:e.get('value') for e in pod['containers'][0]['env']}
            self.assertEqual(env['PIP_NO_INDEX'], '1')
            self.assertEqual(env['NPM_CONFIG_OFFLINE'], 'true')
            self.assertEqual({v['name'] for v in pod['volumes']}, {'workspace', 'tmp'})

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
            self.assertEqual(env['TRACEPILOT_PIP_CONFIG_MOUNTED'], '1')
            self.assertEqual(env['NPM_CONFIG_USERCONFIG'], '/etc/tracepilot/npmrc')
            self.assertEqual(env['TRACEPILOT_NPM_CONFIG_MOUNTED'], '1')
            self.assertEqual(env['NODE_EXTRA_CA_CERTS'], '/etc/tracepilot/ca-bundle.crt')
            self.assertTrue(all(m.get('readOnly') for m in container['volumeMounts'][2:]))
            probe = self.schedule(probe=True)
            self.assertEqual({v['name'] for v in probe['volumes']}, {'workspace', 'tmp'})

if __name__ == '__main__':
    unittest.main()

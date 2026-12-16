"""Run on a fresh migrated DB with Chromium, OpenSSL, venv and npm installed."""
import hashlib
import io
import os
import subprocess
import tarfile
import tempfile
import threading
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

from flask import Flask, Response, request
from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server

from smoke import app, controller, db, serve
from service.runtime_registries import validate_content


@contextmanager
def mirror(root, scheme):
    key, cert = root / 'key.pem', root / 'ca.pem'
    subprocess.run([
        'openssl', 'req', '-newkey', 'rsa:2048', '-nodes', '-x509', '-days', '1',
        '-subj', '/CN=localhost', '-addext', 'subjectAltName=DNS:localhost',
        '-keyout', str(key), '-out', str(cert)
    ], check=True, capture_output=True)
    wheel = io.BytesIO()
    with zipfile.ZipFile(wheel, 'w') as archive:
        archive.writestr('regtest.py', 'value = 1')
        archive.writestr('regtest-1.0.dist-info/METADATA', 'Metadata-Version: 2.1\nName: regtest\nVersion: 1.0\n')
        archive.writestr('regtest-1.0.dist-info/WHEEL', 'Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n')
        archive.writestr('regtest-1.0.dist-info/RECORD', '')
    tar = io.BytesIO()
    with tarfile.open(fileobj=tar, mode='w:gz') as archive:
        # A successful npm install also verifies that lifecycle scripts were skipped.
        content = b'{"name":"regtest","version":"1.0.0","scripts":{"postinstall":"exit 1"}}'
        item = tarfile.TarInfo('package/package.json')
        item.size = len(content)
        archive.addfile(item, io.BytesIO(content))

    packages = Flask('mirror')
    downloads = set()

    @packages.get('/fallback/<path:name>')
    def fallback(name):
        downloads.add('fallback')
        return '', 404

    @packages.get('/simple/nowheel/')
    def no_wheel():
        return '<a href="/nowheel-1.0.tar.gz">source only</a>'

    @packages.get('/simple/regtest/')
    def index():
        # A slow preflight must not consume the real pip installation budget.
        if scheme == 'http' and request.user_agent.string.startswith('Python-urllib/'):
            time.sleep(6)
        return '<a href="/regtest-1.0-py3-none-any.whl">regtest</a>'

    @packages.get('/npm/regtest')
    def metadata():
        if scheme == 'https' and request.user_agent.string.startswith('Python-urllib/'):
            return '', 504
        dist = {'tarball': url + '/pkg.tgz', 'shasum': hashlib.sha1(tar.getvalue()).hexdigest()}
        return {'name': 'regtest', 'dist-tags': {'latest': '1.0.0'},
                'versions': {'1.0.0': {'name': 'regtest', 'version': '1.0.0', 'dist': dist}}}

    @packages.get('/regtest-1.0-py3-none-any.whl')
    @packages.get('/pkg.tgz')
    def download():
        kind = 'pip' if request.path.endswith('.whl') else 'npm'
        downloads.add(kind)
        return Response((wheel if kind == 'pip' else tar).getvalue(), mimetype='application/octet-stream')

    tls = (str(cert), str(key)) if scheme == 'https' else None
    server = make_server('127.0.0.1', 0, packages, ssl_context=tls, threaded=True)
    url = f'{scheme}://localhost:{server.server_port}'
    # Simulate a default pip configuration baked into an operator image.
    (root / 'pip').mkdir(exist_ok=True)
    (root / 'pip/pip.conf').write_text(
        f'[global]\nextra-index-url={url}/fallback/global/\n[install]\nextra-index-url={url}/fallback/install/')
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield url, cert, downloads
    finally:
        server.shutdown()
        server.server_close()


class LocalBatch:
    """Execute the scheduled container command locally after the controller commits."""
    def __init__(self, cert):
        self.cert = cert
        self.job = None

    def read_namespaced_job(self, name, namespace, **kwargs):
        if self.job is None:
            raise controller.ApiException(status=404)
        assert self.job.metadata.name == name
        return self.job

    def create_namespaced_job(self, namespace, body, **kwargs):
        self.container, = body['spec']['template']['spec']['containers']
        name = body['metadata']['name']
        self.job = SimpleNamespace(metadata=SimpleNamespace(name=name, uid=name), status=None)
        return self.job

    def environment(self):
        mount, = [m for m in self.container['volumeMounts'] if m['name'] == 'runtime-ca']
        env = {v['name']: str(self.cert) if v['value'] == mount['mountPath'] else v['value']
               for v in self.container['env'] if 'value' in v}
        return {'PATH': os.environ['PATH'], 'XDG_CONFIG_DIRS':str(self.cert.parent),
                'NO_PROXY':'localhost,127.0.0.1', **env}

    def execute(self):
        command = self.container['command']
        assert command == ['python', '-m', 'service.runtime_diagnostics']
        result = subprocess.run(command, timeout=70, env=self.environment())
        condition = SimpleNamespace(type='Failed' if result.returncode else 'Complete', status='True')
        self.job.status = SimpleNamespace(conditions=[condition])


def register(page, kind, url, cert, downloads):
    scheme = url.split(':', 1)[0]
    alias = f'{kind}-{scheme}-mirror'
    page.locator('#registry-add').click()
    form = page.locator('#registry-form')
    form.locator('[name=kind]').select_option(kind)
    form.locator('[name=alias]').fill(alias)
    # Use the administrator's actual rendered example, changing only the mirror.
    page.locator('[aria-controls="registry-help"]').click()
    guide = page.locator('#registry-help')
    expect(guide).to_be_visible()
    endpoint = url + ('/simple/' if kind == 'pip' else '/npm/')
    examples = []
    for text in guide.locator('pre code.language-ini').all_inner_texts():
        if text.startswith('[global]') != (kind == 'pip'):
            continue
        example = validate_content(kind, text)
        if urlsplit(example).scheme == scheme:
            examples.append(text.strip().replace(example, endpoint).replace(
                urlsplit(example).netloc, urlsplit(url).netloc))
    config, = examples
    assert validate_content(kind, config) == endpoint
    page.keyboard.press('Escape')
    expect(guide).to_be_hidden()
    if scheme == 'http':
        form.locator('#registry-file').set_input_files({
            'name':'pip.conf' if kind == 'pip' else '.npmrc', 'mimeType':'text/plain', 'buffer':config.encode()})
    else:
        form.locator('textarea').fill(config)
    expect(form.locator('textarea')).to_have_value(config)
    save = form.locator('#registry-save')
    packages = ['missingpackage', 'regtest']
    if kind == 'pip' and scheme == 'http':
        packages.insert(1, 'nowheel')
    for package in packages:
        form.locator('[name=package]').fill(package)
        expect(save).to_be_disabled()
        with page.expect_response('**/admin/runtime/diagnostics') as started:
            form.locator('#registry-test').click()
        assert started.value.ok, started.value.text()
        pid = started.value.json()['id']
        batch = LocalBatch(cert)
        controller.check_probes(None, batch)
        batch.execute()
        controller.check_probes(None, batch)
        probe = page.request.get(os.environ['PUBLIC_ORIGIN'] + '/admin/runtime/diagnostics/' + pid).json()
        stage = 'python' if kind == 'pip' else 'npm'
        assert 'fallback' not in downloads
        if package == 'nowheel':
            assert probe == {'status':'failed', 'stages':{'environment':'passed', 'registry':'passed', 'python':'missing'}}, probe
            expect(form.locator('#registry-result')).to_contain_text('wheel')
            expect(save).to_be_disabled()
        elif package == 'missingpackage':
            assert probe == {'status': 'failed', 'stages': {'environment': 'passed', 'registry': 'missing'}}, probe
            expect(form.locator('#registry-result')).to_contain_text('package name')
            expect(save).to_be_disabled()
        else:
            metadata = {('pip','http'): 'timeout', ('npm','https'): 'http504'}.get((kind, scheme), 'passed')
            assert probe == {'status': 'passed', 'stages': {'environment': 'passed', 'registry': metadata, stage: 'passed'}}, probe
    assert kind in downloads
    expect(save).to_be_enabled(timeout=12000)
    save.click()
    expect(page.locator('#registry-dialog')).to_be_hidden()
    page.reload()
    card = page.locator('#registry-list article').filter(has_text=alias)
    card.locator('button').first.click()
    expect(form.locator('textarea')).to_have_value(config)
    form.locator('#registry-cancel').click()


def verify_saved_profile(page, scheme, cert, downloads):
    """Exercise a regular analysis Job's environment after registration, without a live cluster."""
    page.locator('.system-nav a[href="#profiles"]').click()
    page.locator('#profile-add').click()
    profile = page.locator('#profile-form')
    profile.locator('[name=name]').fill(f'Mirror {scheme}')
    profile.locator('[name=is_default]').check()
    for kind in ('pip', 'npm'):
        profile.locator(f'[name={kind}_registry]').select_option(f'{kind}-{scheme}-mirror')
    profile.locator('[type=submit]').click()
    expect(page.locator('#profile-dialog')).to_be_hidden()

    with db() as c:
        storage = c.execute("INSERT INTO personal_storage(owner_id,name) VALUES ('alice',%s) RETURNING id",
                            (f'Files {scheme}',)).fetchone()['id']
        session = c.execute("INSERT INTO analysis_session(owner_id,storage_id) VALUES ('alice',%s) RETURNING id",
                            (storage,)).fetchone()['id']
        run = c.execute("""INSERT INTO analysis_run(session_id,storage_id,request_key,prompt)
                         VALUES (%s,%s,%s,'test') RETURNING id,storage_id,runtime_profile_snapshot""",
                        (session, storage, uuid4())).fetchone()
    snapshot = run['runtime_profile_snapshot']
    assert snapshot['name'] == f'Mirror {scheme}'
    batch = LocalBatch(cert)
    with patch.dict(os.environ, {'S3_BUCKET': 'fixture'}):
        controller.schedule(None, batch, run, profile=snapshot)
    assert batch.container['command'] == ['python', '-m', 'service.worker']
    env = batch.environment()
    for kind in ('pip', 'npm'):
        assert env[f'TRACEPILOT_{kind.upper()}_CONFIG'] == snapshot[f'{kind}_registry_content']
    downloads.clear()
    # Run the production environment builder in a clean process, with no probe flags.
    subprocess.run(['python', '-c', """
import subprocess, tempfile
from pathlib import Path
from service.worker import agent_environment
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    env = agent_environment(root, shared_cache=root / 'empty')
    for key in ('PIP_CONFIG_FILE', 'NPM_CONFIG_USERCONFIG', 'NPM_CONFIG_GLOBALCONFIG'):
        assert Path(env[key]).is_file()
    actual = subprocess.check_output(['npm', 'config', 'get', 'globalconfig'], env=env, cwd=tmp, text=True, timeout=10)
    assert actual.strip() == env['NPM_CONFIG_GLOBALCONFIG']
    assert Path(actual.strip()).read_bytes() == b''
    def run(*args):
        subprocess.run(args, env=env, cwd=tmp, check=True, timeout=15)
    run('python', '-m', 'pip', 'install', '--disable-pip-version-check', 'regtest')
    run('python', '-c', 'import regtest; assert regtest.value == 1')
    run('npm', 'install', '--prefix', str(root / 'npm-project'), '--ignore-scripts', '--no-audit', '--no-fund', 'regtest')
    run('node', '-e', "if (require('regtest/package.json').version !== '1.0.0') process.exit(1)")
"""], env=env, check=True, timeout=40)
    assert downloads == {'pip', 'npm'}, downloads
    page.locator('.system-nav a[href="#registries"]').click()
    diagnostics = page.locator('#runtime-diagnostics')
    diagnostics.locator('[name=profile_id]').select_option(label=snapshot['name'])
    for kind in ('pip', 'npm'):
        diagnostics.locator(f'[name={kind}_package]').fill('regtest')
    downloads.clear()
    with page.expect_response('**/admin/runtime/diagnostics') as started:
        diagnostics.locator('[type=submit]').click()
    assert started.value.ok, started.value.text()
    batch = LocalBatch(cert)
    controller.check_probes(None, batch)
    batch.execute()
    controller.check_probes(None, batch)
    expect(diagnostics.locator('#runtime-diagnostics-status')).to_have_text(
        'Package registry test passed.', timeout=12000)
    assert downloads == {'pip', 'npm'}, downloads


def main():
    host = serve(app)
    os.environ.update(PUBLIC_ORIGIN=host, INTERNAL_URL=host, WORKER_IMAGE='local',
                      RUNTIME_CLASS='local', RUNTIME_CA_CONFIG_MAP='mirror-ca')
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get('CHROMIUM_PATH'), args=['--no-sandbox'])
        page = browser.new_page(http_credentials={'username': 'operator', 'password': 'pw'})
        page.goto(host + '/admin/system#registries')
        for scheme in ('http', 'https'):
            with mirror(Path(tmp), scheme) as (url, cert, downloads):
                for kind in ('pip', 'npm'):
                    register(page, kind, url, cert, downloads)
                verify_saved_profile(page, scheme, cert, downloads)
        browser.close()
    print('Tested and saved both registries using real pip and npm over HTTP and HTTPS.')


if __name__ == '__main__':
    main()

"""Run on a fresh migrated DB with Chromium, OpenSSL, venv and npm installed."""
import hashlib
import io
import os
import subprocess
import tarfile
import tempfile
import threading
import zipfile
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

from flask import Flask, Response, request
from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server

from smoke import app, controller, serve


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

    @packages.get('/simple/regtest/')
    def index():
        return '<a href="/regtest-1.0-py3-none-any.whl">regtest</a>'

    @packages.get('/npm/regtest')
    def metadata():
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
    server = make_server('127.0.0.1', 0, packages, ssl_context=tls)
    url = f'{scheme}://localhost:{server.server_port}'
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

    def execute(self):
        container = self.container
        assert container['command'] == ['python', '-m', 'service.runtime_diagnostics']
        mount, = [m for m in container['volumeMounts'] if m['name'] == 'runtime-ca']
        env = {v['name']: str(self.cert) if v['value'] == mount['mountPath'] else v['value']
               for v in container['env']}
        result = subprocess.run(container['command'], timeout=40, env={
            'PATH': os.environ['PATH'], 'NO_PROXY': 'localhost,127.0.0.1', **env})
        condition = SimpleNamespace(type='Failed' if result.returncode else 'Complete', status='True')
        self.job.status = SimpleNamespace(conditions=[condition])


def register(page, kind, url, cert, downloads):
    scheme = url.split(':', 1)[0]
    alias = f'{kind}-{scheme}-mirror'
    if kind == 'pip':
        endpoint = url + '/simple/'
        config = f'[global]\nindex-url = {endpoint}'
        retries = 'retries=0'
    else:
        endpoint = url + '/npm/'
        config = f'registry={endpoint}'
        retries = 'fetch-retries=0'
    if scheme == 'https':
        config += '\n' + retries
    page.locator('#registry-add').click()
    form = page.locator('#registry-form')
    form.locator('[name=kind]').select_option(kind)
    form.locator('[name=alias]').fill(alias)
    form.locator('textarea').fill(endpoint if scheme == 'http' else config)
    save = form.locator('#registry-save')
    for package in ('missingpackage', 'regtest'):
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
        if package == 'missingpackage':
            assert probe == {'status': 'failed', 'stages': {'environment': 'passed', stage: 'missing'}}, probe
            expect(form.locator('#registry-result')).to_contain_text('package name')
            expect(save).to_be_disabled()
        else:
            assert probe == {'status': 'passed', 'stages': {'environment': 'passed', stage: 'passed'}}, probe
    assert kind in downloads
    expect(save).to_be_enabled(timeout=12000)
    save.click()
    expect(page.locator('#registry-dialog')).to_be_hidden()
    page.reload()
    card = page.locator('#registry-list article').filter(has_text=alias)
    card.locator('button').first.click()
    expect(form.locator('textarea')).to_have_value(config)
    form.locator('#registry-cancel').click()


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
        browser.close()
    print('Tested and saved both registries using real pip and npm over HTTP and HTTPS.')


if __name__ == '__main__':
    main()

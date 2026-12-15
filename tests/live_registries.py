"""Opt-in live registration test. Use a fresh, migrated, disposable test database."""
import argparse
import os

from playwright.sync_api import expect, sync_playwright

from registry_integration import LocalBatch
from smoke import app, controller, serve
from service.runtime_registries import validate_url


class LiveBatch(LocalBatch):
    """Use the controller's command and probe credentials with the host network settings."""
    def environment(self):
        env = {item['name']:item['value'] for item in self.container['env'] if 'value' in item}
        for key in ('PATH', 'HTTP_PROXY', 'HTTPS_PROXY', 'NO_PROXY', 'SSL_CERT_FILE',
                    'NODE_EXTRA_CA_CERTS', 'REQUESTS_CA_BUNDLE', 'PIP_CERT'):
            for name in (key, key.lower()):
                if name in os.environ:
                    env[name] = os.environ[name]
        env['NO_PROXY'] = env['no_proxy'] = ','.join(filter(None, [
            env.get('NO_PROXY'), env.get('no_proxy'), 'localhost', '127.0.0.1']))
        return env


def register(page, kind, endpoint, package):
    alias = 'live-' + kind
    page.locator('#registry-add').click()
    form = page.locator('#registry-form')
    form.locator('[name=kind]').select_option(kind)
    form.locator('[name=alias]').fill(alias)
    form.locator('textarea').fill(validate_url(endpoint))
    form.locator('[name=package]').fill(package)
    save = form.locator('#registry-save')
    expect(save).to_be_disabled()
    with page.expect_response('**/admin/runtime/diagnostics') as start:
        form.locator('#registry-test').click()
    assert start.value.ok, start.value.status
    pid = start.value.json()['id']
    batch = LiveBatch(None)
    controller.check_probes(None, batch)
    batch.execute()
    controller.check_probes(None, batch)
    probe = page.request.get(os.environ['PUBLIC_ORIGIN'] + '/admin/runtime/diagnostics/' + pid).json()
    print(kind, package, probe, flush=True)
    assert probe['status'] == 'passed'
    assert probe['stages']['python' if kind == 'pip' else 'npm'] == 'passed'
    expect(save).to_be_enabled(timeout=10000)
    save.click()
    expect(page.locator('#registry-dialog')).to_be_hidden()
    page.reload()
    page.locator('#registry-list article').filter(has_text=alias).locator('button').first.click()
    expect(form.locator('textarea')).to_have_value(
        ('[global]\nindex-url = ' if kind == 'pip' else 'registry=') + endpoint)
    form.locator('#registry-cancel').click()
    print(kind, 'saved and reopened', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--public', action='store_true', help='Test official PyPI and npm endpoints')
    parser.add_argument('--pip-url', type=validate_url)
    parser.add_argument('--npm-url', type=validate_url)
    parser.add_argument('--pip-package', default='requests')
    parser.add_argument('--npm-package', default='lodash')
    args = parser.parse_args()
    if args.public and (args.pip_url or args.npm_url):
        parser.error('Choose either --public or explicit endpoints.')
    if args.public:
        args.pip_url = 'https://pypi.org/simple/'
        args.npm_url = 'https://registry.npmjs.org/'
    if not (args.pip_url or args.npm_url):
        parser.error('Specify --pip-url, --npm-url or --public.')
    host = serve(app)
    os.environ.update(PUBLIC_ORIGIN=host, INTERNAL_URL=host, WORKER_IMAGE='local', RUNTIME_CLASS='local')
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get('CHROMIUM_PATH'), args=['--no-sandbox'])
        page = browser.new_page(http_credentials={'username':'operator', 'password':'pw'}, locale='en')
        page.goto(host + '/admin/system#registries')
        if args.pip_url:
            register(page, 'pip', args.pip_url, args.pip_package)
        if args.npm_url:
            register(page, 'npm', args.npm_url, args.npm_package)
        browser.close()


if __name__ == '__main__':
    main()

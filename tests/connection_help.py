"""Exercise setup guides, real protocol probes and registration on a disposable database."""
import json
import os
from pathlib import Path
import subprocess
import sys

from playwright.sync_api import expect, sync_playwright


DESKTOP = {"width": 1440, "height": 900}
MOBILE = {"width": 390, "height": 844}


def stdio_fixture():
    for line in sys.stdin:
        request = json.loads(line)
        if request['method'] == 'notifications/initialized':
            continue
        if request['method'] == 'initialize':
            result = {'protocolVersion': '2025-06-18', 'capabilities': {'tools': {}}}
        else:
            assert request['method'] == 'tools/list'
            result = {'tools': [{'name': 'example', 'inputSchema': {'type': 'object'}}]}
        print(json.dumps({'jsonrpc': '2.0', 'id': request['id'], 'result': result}), flush=True)


def check_guide(page, form, method, kind):
    toggle = page.locator('#help-toggle')
    guide = page.locator('#connection-help')
    modal = page.locator('#connection-help:modal')
    label = form.locator('[name=label]')
    transport = form.locator('[name=transport]')
    expect(guide).to_be_hidden()
    expect(toggle).to_have_attribute('aria-expanded', 'false')
    label.fill('fixture-' + method)
    toggle.click()
    expect(guide).to_be_visible()
    expect(modal).to_have_count(0)
    expect(toggle).to_have_attribute('aria-expanded', 'true')
    expect(label).to_have_value('fixture-' + method)

    transport.select_option(method)
    expect(guide.locator('[data-method]:visible')).to_have_attribute('data-method', method)
    expect(guide.locator('h4')).to_have_count(2)
    expect(guide.locator('ol li').first).to_be_visible()
    expect(guide.locator('blockquote')).to_be_visible()
    example = guide.locator('pre code.language-json').inner_text().strip()
    assert json.loads(example)['type'] == ('http' if kind == 'servers' else 'jsonrpc')
    page.evaluate("navigator.clipboard.writeText('')")
    guide.locator('#copy-example').click()
    page.wait_for_function("async expected => (await navigator.clipboard.readText()).trim() === expected",
                           arg=example)
    page.keyboard.press('Escape')
    expect(guide).to_be_hidden()
    expect(toggle).to_be_focused()

    page.set_viewport_size(MOBILE)
    toggle.click()
    expect(modal).to_be_visible()
    page.keyboard.press('Escape')
    expect(guide).to_be_hidden()
    expect(toggle).to_be_focused()
    toggle.click()
    expect(modal).to_be_visible()
    page.set_viewport_size(DESKTOP)
    expect(modal).to_have_count(0)
    expect(guide).to_be_visible()
    page.set_viewport_size(MOBILE)
    expect(modal).to_be_visible()
    guide.locator('#help-close').click()
    expect(guide).to_be_hidden()
    expect(toggle).to_have_attribute('aria-expanded', 'false')
    page.set_viewport_size(DESKTOP)
    expect(label).to_have_value('fixture-' + method)
    expect(transport).to_have_value(method)


def check_other_guides(page, host):
    for key, path, opener in [
        ('skills', '/settings/skills', None),
        ('tools', '/', '#open-tools'),
        ('connection', '/settings/connections/personal?new=models', None),
        ('profile', '/admin/system#profiles', '#profile-add'),
        ('bounds', '/admin/system#profiles', '#bounds-open'),
        ('registry', '/admin/system#registries', '#registry-add'),
    ]:
        page.set_viewport_size(DESKTOP)
        page.goto(host + path)
        if opener:
            page.locator(opener).click()
        toggle = page.locator(f'[aria-controls="{key}-help"]')
        toggle.click()
        panel = page.locator(f'#{key}-help')
        expect(panel).to_be_visible()
        expect(panel.locator('h4').nth(1)).to_be_visible()
        expect(panel.locator('li').first).to_be_visible()
        assert panel.evaluate("""g => {
            const r = g.getBoundingClientRect(), host = g.parentElement.closest('dialog');
            return r.right <= innerWidth && (!host || r.left > host.getBoundingClientRect().right);
        }"""), key
        page.set_viewport_size(MOBILE)
        expect(page.locator(f'#{key}-help:modal')).to_be_visible()
        page.keyboard.press('Escape')
        expect(toggle).to_be_focused()
        if opener:
            page.keyboard.press('Escape')


def main():
    from smoke import app, db, provider, serve, token
    host, upstream = serve(app), serve(provider)
    os.environ['PUBLIC_ORIGIN'] = host
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get('CHROMIUM_PATH'), args=['--no-sandbox'])
        page = browser.new_page(http_credentials={'username':'operator','password':'pw'}, locale='ko',
                                viewport=DESKTOP, permissions=['clipboard-read', 'clipboard-write'])
        page.set_default_timeout(8000)
        for method, path, key in [('http','/mcp','mcp-fixture-secret'),('sse','/legacy','legacy-fixture-key'),
                                  ('jsonrpc','/agent','agent-key'),('stream','/agent','agent-key'),
                                  ('stdio',None,None)]:
            kind = 'servers' if method in ('http','sse','stdio') else 'agents'
            page.goto(host + '/settings/connections/shared?new=' + kind)
            form = page.locator('.connection-editor')
            check_guide(page, form, method, kind)
            save = form.locator('button[type=submit]')
            expect(save).to_be_disabled()
            if path:
                form.locator('[name=url]').fill(upstream + path)
                if method != 'http':
                    form.locator('[name=auth_header]').select_option('X-API-Key')
                form.locator('[name=token]').fill('incorrect')
                with page.expect_response('**/shared/test') as failure:
                    form.locator('#test-connection').click()
                assert failure.value.status == 422
                expect(save).to_be_disabled()
                form.locator('[name=token]').fill(key)
                form.locator('button[id^=toggle-]').click()
                assert key not in form.locator('textarea:visible').input_value()
            else:
                form.locator('[name=command]').fill(sys.executable)
                for arg in [str(Path(__file__).resolve()), '--fixture']:
                    form.locator('#add-argument').click()
                    form.locator('[name=argument]').last.fill(arg)
            with page.expect_response('**/shared/test') as response:
                form.locator('#test-connection').click()
            assert response.value.ok, response.value.status
            if not path:
                # Run the actual stdio worker locally. Stand in for the Job controller only.
                pid = response.value.json()['id']
                subprocess.run([sys.executable,'-m','service.mcp_probe'],check=True,timeout=15,
                               env={**os.environ,'RUN_URL':host+'/internal/'+pid,'RUN_TOKEN':token('probe-'+pid)})
                with db() as c:
                    c.execute("UPDATE connection_probe SET status='passed' WHERE id=%s AND status='queued'",(pid,))
            expect(save).to_be_enabled()
            expect(form.locator('#test-status')).to_contain_text('MCP' if kind == 'servers' else 'A2A')
            save.click()
            expect(page.locator('.connection-card').filter(has_text='fixture-'+method)).to_be_visible()
            print('Passed',method,flush=True)
        check_other_guides(page, host)
        browser.close()


if __name__ == '__main__':
    if '--fixture' in sys.argv:
        stdio_fixture()
    else:
        main()

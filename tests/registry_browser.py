"""Exercise real registry and profile APIs with a simulated successful Kubernetes Job."""
import json
import os
from playwright.sync_api import expect, sync_playwright
from smoke import app, db, serve


def main():
    host = serve(app)
    os.environ['PUBLIC_ORIGIN'] = host
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get('CHROMIUM_PATH'),args=['--no-sandbox'])
        page = browser.new_page(http_credentials={'username':'operator','password':'pw'},locale='ko')
        page.goto(host+'/admin/system#profiles')
        page.locator('#profile-add').click()
        profile = page.locator('#profile-form')
        profile.locator('[name=name]').fill('Research')
        profile.locator('[name=pip_registry]').select_option('!disabled')
        page.locator('#profile-add-registry').click()
        form = page.locator('#registry-form')
        expect(form.locator('[name=package]')).to_have_value('requests')
        expect(form.locator('textarea')).to_have_value('')
        form.locator('[name=alias]').fill('python')
        warning = form.locator('#registry-http-warning')
        expect(warning).to_be_hidden()
        form.locator('textarea').fill('http://mirror.local/simple/')
        expect(warning).to_be_visible()
        form.locator('textarea').fill('http://user:secret@mirror.local/simple/')
        form.locator('#registry-test').click()
        expect(form.locator('#registry-result')).to_contain_text('HTTPS')
        save = form.locator('#registry-save')
        expect(save).to_be_disabled()
        form.locator('textarea').fill('https://mirror.local/simple/')
        expect(warning).to_be_hidden()
        stages = form.locator('#registry-stages li')
        for failure, message in [
            (dict(registry='passed', python='deadline', job='deadline'), 'Kubernetes Job'),
            (dict(registry='tls'), 'TLS'),
            (dict(registry='missing'), 'HTTP 404'),
            (dict(registry='passed', python='missing'), 'wheel'),
            (dict(registry='timeout', python='access'), '접근이 거부'),
            (dict(registry='http408', python='timeout'), '패키지 관리자'),
        ]:
            with page.expect_response('**/admin/runtime/diagnostics') as started:
                form.locator('#registry-test').click()
            assert started.value.ok
            expect(form.locator('textarea')).to_have_value('[global]\nindex-url = https://mirror.local/simple/')
            expect(stages).to_have_count(3)
            expect(save).to_be_disabled()
            with db() as c:
                c.execute("""UPDATE connection_probe SET status='failed',
                    config=config || %s::jsonb WHERE id=%s""",
                    (json.dumps({'stages':dict(environment='passed', **failure)}), started.value.json()['id']))
            expect(form.locator('#registry-result')).to_contain_text(message)
            expect(stages.nth(1)).to_contain_text('HTTP')
            expect(stages.nth(2)).to_contain_text('pip')
            if failure['registry'] in ('timeout', 'http408'):
                expect(stages.nth(1)).to_contain_text('소켓' if failure['registry'] == 'timeout' else 'HTTP 408')
                expect(stages.nth(1)).to_contain_text('설치 성공 여부')
                expect(stages.nth(1)).not_to_have_attribute('data-error', 'true')
            expect(stages.nth(2 if 'python' in failure else 1)).to_have_attribute('data-error','true')
            expect(save).to_be_disabled()
        form.locator('[name=kind]').select_option('npm')
        expect(stages).to_have_count(0)
        expect(form.locator('[name=package]')).to_have_value('lodash')
        form.locator('[name=alias]').fill('frontend')
        config = 'registry=https://packages.example.org/npm/\nstrict-ssl=true\n'
        form.locator('#registry-file').set_input_files({'name':'.npmrc','mimeType':'text/plain','buffer':config.encode()})
        expect(form.locator('textarea')).to_have_value(config)
        form.locator('[name=package]').fill('typescript')
        expect(save).to_be_disabled()
        for width in (375,1280):
            page.set_viewport_size({'width':width,'height':720})
            assert page.locator('#registry-dialog').evaluate('d => d.scrollWidth <= d.clientWidth')
        with page.expect_response('**/admin/runtime/diagnostics') as response:
            form.locator('#registry-test').click()
        assert response.value.ok, response.value.text()
        with db() as c:
            c.execute("""UPDATE connection_probe SET status='running',
                config=config || '{"stages":{"environment":"passed","registry":"http504","npm":"running"}}'::jsonb
                WHERE id=%s""",(response.value.json()['id'],))
        expect(stages.nth(1)).to_contain_text('HTTP 504')
        expect(stages.nth(1)).to_contain_text('설치 성공 여부')
        expect(save).to_be_disabled()
        with db() as c:
            c.execute("""UPDATE connection_probe SET status='passed',
                config=config || '{"stages":{"environment":"passed","registry":"http504","npm":"passed"}}'::jsonb
                WHERE id=%s""",(response.value.json()['id'],))
        expect(save).to_be_enabled(timeout=12000)
        expect(stages.nth(2)).to_contain_text('npm')
        expect(stages.nth(1)).to_contain_text('HTTP 504')
        expect(form.locator('[data-error=true]')).to_have_count(0)
        for stage in (stages.nth(0), stages.nth(2)):
            expect(stage).to_contain_text('성공')
        save.click()
        expect(profile.locator('[name=npm_registry]')).to_have_value('frontend')
        expect(profile.locator('[name=pip_registry]')).to_have_value('!disabled')
        expect(profile.locator('[name=name]')).to_have_value('Research')
        profile.locator('[type=submit]').click()
        expect(page.locator('#profile-dialog')).to_be_hidden()
        page.locator('.system-nav a[href="#registries"]').click()
        card = page.locator('#registry-list article').filter(has_text='frontend')
        expect(card).to_contain_text('Research')
        expect(card.locator('button').last).to_be_disabled()
        card.locator('button').first.click()
        expect(form.locator('textarea')).to_have_value(config)
        expect(save).to_be_disabled()
        browser.close()
    print('Nested registry registration, imported npmrc, offline choice and linked profile passed.')


if __name__ == '__main__':
    main()

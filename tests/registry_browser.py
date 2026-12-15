"""Exercise real registry and profile APIs with a simulated successful Kubernetes Job."""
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
        form.locator('[name=kind]').select_option('npm')
        form.locator('[name=alias]').fill('frontend')
        config = 'registry=https://packages.example.org/npm/\nstrict-ssl=true\n'
        form.locator('#registry-file').set_input_files({'name':'.npmrc','mimeType':'text/plain','buffer':config.encode()})
        expect(form.locator('textarea')).to_have_value(config)
        form.locator('[name=package]').fill('typescript')
        save = form.locator('#registry-save')
        expect(save).to_be_disabled()
        for width in (375,1280):
            page.set_viewport_size({'width':width,'height':720})
            assert page.locator('#registry-dialog').evaluate('d => d.scrollWidth <= d.clientWidth')
        with page.expect_response('**/admin/runtime/diagnostics') as response:
            form.locator('#registry-test').click()
        assert response.value.ok, response.value.text()
        with db() as c:
            c.execute("UPDATE connection_probe SET status='passed' WHERE id=%s",(response.value.json()['id'],))
        expect(save).to_be_enabled(timeout=12000)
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

"""Personal and administrator navigation must stay distinct even for a site admin."""
import os

from playwright.sync_api import expect, sync_playwright

from smoke import app, serve


def main():
    host = serve(app)
    os.environ['PUBLIC_ORIGIN'] = host
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get('CHROMIUM_PATH'), args=['--no-sandbox'])
        for user, width, locale in [('alice', 390, 'ko'), ('operator', 1280, 'en')]:
            page = browser.new_page(http_credentials={'username':user, 'password':'pw'},
                                    locale=locale, viewport={'width':width, 'height':800})
            origin = host + '/?view=chats'
            page.goto(origin)
            nav = page.locator('#desktop-nav')
            expect(nav.locator('a[href^="/settings/"]')).to_have_count(0)
            if user == 'alice':
                expect(page.locator('#admin-console')).to_have_count(0)
                page.locator('#nav-toggle').click()
            nav.locator('#account-nav').click()
            panel = page.locator('#account-panel')
            expect(panel).to_be_visible()
            expect(panel.locator('a')).to_have_count(4)
            expect(panel.locator('a[href="/settings/library"]')).to_be_visible()
            expect(panel.locator('a[href^="/admin/"]')).to_have_count(0)
            expect(panel.locator('#theme')).to_be_visible()
            expect(panel.locator('#ui-language')).to_be_visible()
            panel.locator('a[href="/settings/connections/personal"]').click()
            expect(page.locator('body')).to_have_attribute('data-area', 'personal')
            expect(nav.locator('a[href^="/admin/"]')).to_have_count(0)
            page.locator('#add-connection').click()
            personal_title = page.locator('#connection-dialog-title').inner_text()
            page.go_back()
            if user == 'alice':
                page.locator('#nav-toggle').click()
            nav.locator('.return-work').click()
            expect(page).to_have_url(origin)
            if user == 'operator':
                nav.locator('#admin-console').click()
                expect(page.locator('body')).to_have_attribute('data-area', 'admin')
                expect(nav.locator('.history, a[href="/settings/memory"]')).to_have_count(0)
                nav.locator('a[href="/settings/connections/shared"]').click()
                page.locator('#add-connection').click()
                shared_title = page.locator('#connection-dialog-title').inner_text()
                assert 'shared' in shared_title.lower() and 'personal' in personal_title.lower()
            else:
                for path in ['/admin/system','/admin/storage','/admin/runtime-registries','/settings/connections/shared']:
                    assert page.request.get(host + path).status == 403
            if user == 'operator':
                for kind in ('models', 'servers', 'agents'):
                    page.goto(host + '/settings/connections/shared?new=' + kind)
                    dialog = page.locator('#connection-dialog')
                    expect(dialog).to_be_visible()
                    for w, h in [(1366, 810), (768, 700), (390, 844), (320, 570)]:
                        page.set_viewport_size({'width': w, 'height': h})
                        assert dialog.evaluate('d => d.scrollWidth <= d.clientWidth && d.offsetHeight < innerHeight')
                        if w == 1366:
                            assert dialog.evaluate('d => d.offsetWidth >= 720')
                    if kind != 'models':
                        dialog.locator('button[id^="toggle-"]').click()
                        expect(dialog.locator('textarea:visible')).to_be_visible()
                        assert dialog.evaluate('d => d.scrollWidth <= d.clientWidth')
            page.close()
        browser.close()
    print('Account menu, workspace return, connection scope and admin navigation passed.')


if __name__ == '__main__':
    main()

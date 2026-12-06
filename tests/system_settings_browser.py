"""Exercise system settings as an admin and regular user in Chromium."""
import os

from smoke import app, serve
from playwright.sync_api import expect, sync_playwright


def main():
    host = serve(app)
    os.environ['PUBLIC_ORIGIN'] = host
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get('CHROMIUM_PATH'), args=['--no-sandbox'])
        admin = browser.new_context(http_credentials={'username': 'operator', 'password': 'pw'}, locale='en')
        page = admin.new_page()
        page.goto(host + '/')
        page.get_by_role('link', name='System settings').click()
        # Wait for the navigation the click started before reading the new page.
        page.wait_for_url('**/admin/system')
        expect(page.get_by_role('heading', name='System settings')).to_be_visible()
        assert page.locator('[name=max_runtimes]').input_value()
        assert page.locator('[name=revision]').input_value()
        page.locator('[name=max_runtimes]').fill('3')
        page.locator('[name=analysis_timeout_seconds]').fill('120')
        page.locator('[name=probe_timeout_seconds]').fill('30')
        page.get_by_role('button', name='Save settings').click()
        expect(page.get_by_role('status')).to_have_text('System settings saved.')
        page.reload()
        assert page.locator('[name=max_runtimes]').input_value() == '3'
        assert page.locator('[name=analysis_timeout_seconds]').input_value() == '120'
        assert page.locator('[name=probe_timeout_seconds]').input_value() == '30'
        # A second open page has a stale revision after the first saves.
        stale = admin.new_page()
        stale.goto(host + '/admin/system')
        page.locator('[name=max_runtimes]').fill('4')
        page.get_by_role('button', name='Save settings').click()
        stale.locator('[name=max_runtimes]').fill('5')
        stale.get_by_role('button', name='Save settings').click()
        expect(stale.get_by_role('alert')).to_be_visible()
        stale.reload()
        assert stale.locator('[name=max_runtimes]').input_value() == '4'
        page.set_viewport_size({'width': 375, 'height': 700})
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        page.locator('#nav-toggle').click()
        expect(page.locator('#mobile-navigation').get_by_role('link', name='System settings')).to_be_visible()
        user = browser.new_page(http_credentials={'username': 'alice', 'password': 'pw'})
        user.goto(host + '/')
        assert user.get_by_role('link', name='System settings').count() == 0
        assert user.goto(host + '/admin/system').status == 403
        browser.close()
    print('Chromium system settings save, conflict, permissions, and mobile navigation passed.')


if __name__ == '__main__':
    main()

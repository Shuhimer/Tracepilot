"""Exercise system settings as an admin and regular user in Chromium."""
import os
import json

from smoke import app, serve, db
from playwright.sync_api import expect, sync_playwright


def main():
    with db() as c:
        c.execute("INSERT INTO personal_storage(owner_id,name) VALUES ('alice','Profile workspace')")
    os.environ['RUNTIME_REGISTRIES_JSON'] = json.dumps({'pip':{'analytics':'python-map'}, 'npm':{'frontend':'node-map'}})
    host = serve(app)
    os.environ['PUBLIC_ORIGIN'] = host
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get('CHROMIUM_PATH'), args=['--no-sandbox'])
        admin = browser.new_context(http_credentials={'username': 'operator', 'password': 'pw'}, locale='en')
        page = admin.new_page()
        page.goto(host + '/')
        page.get_by_role('link', name='Admin console').click()
        # Wait for the navigation the click started before reading the new page.
        page.wait_for_url('**/admin/system')
        expect(page.get_by_role('heading', name='System settings')).to_be_visible()
        nav = page.get_by_role('navigation', name='System settings')
        expect(nav.locator('[aria-current]')).to_have_text('Overview')
        expect(page.locator('#runtime-usage')).to_be_visible()
        expect(page.locator('#limits')).to_be_hidden()
        nav.get_by_role('link', name='Runtime limits').click()
        expect(page.locator('#runtime-usage')).to_be_hidden()
        page.go_back()
        expect(page.locator('#runtime-usage')).to_be_visible()
        page.go_forward()
        expect(page.locator('#limits')).to_be_visible()
        assert page.locator('[name=max_runtimes]').input_value()
        assert page.locator('[name=revision]').input_value()
        page.locator('[name=metrics_mode]').select_option('on')
        page.locator('[name=image_input_mode]').select_option('off')
        page.locator('[name=max_runtimes]').fill('3')
        page.locator('[name=analysis_timeout_seconds]').fill('120')
        page.locator('[name=probe_timeout_seconds]').fill('30')
        page.get_by_role('button', name='Save settings').click()
        expect(page.locator('.settings-notice')).to_have_text('System settings saved.')
        page.reload()
        assert page.locator('[name=max_runtimes]').input_value() == '3'
        assert page.locator('[name=analysis_timeout_seconds]').input_value() == '120'
        assert page.locator('[name=probe_timeout_seconds]').input_value() == '30'
        expect(page.locator('[name=metrics_mode]')).to_have_value('on')
        expect(page.locator('[name=image_input_mode]')).to_have_value('off')
        nav.get_by_role('link', name='Connection policy').click()
        policy = page.locator('#connection-policy')
        policy.locator('#policy-add').click()
        policy.locator('input[type=url]').fill('http://tools.internal:8080')
        policy.locator('[name=allow_http_credentials]').uncheck()
        policy.locator('[type=submit]').click()
        expect(page.locator('#policy-status')).to_have_text('Connection policy saved.')
        page.reload()
        expect(policy.locator('input[type=url]')).to_have_value('http://tools.internal:8080')
        expect(policy.locator('[name=allow_http_credentials]')).not_to_be_checked()
        policy.locator('[name=allow_http]').uncheck()
        expect(policy.locator('[name=allow_http_credentials]')).to_be_disabled()
        policy.locator('.origin-remove').click()
        expect(policy.locator('#policy-empty')).to_be_visible()
        page.once('dialog', lambda dialog: dialog.accept())
        policy.locator('#policy-reset').click()
        expect(page.locator('#policy-status')).to_have_text('Deployment defaults restored.')
        nav.get_by_role('link', name='Runtime limits').click()
        # A second open page has a stale revision after the first saves.
        stale = admin.new_page()
        stale.goto(host + '/admin/system#limits')
        page.locator('[name=max_runtimes]').fill('4')
        page.get_by_role('button', name='Save settings').click()
        stale.locator('[name=max_runtimes]').fill('5')
        stale.get_by_role('button', name='Save settings').click()
        expect(stale.get_by_role('alert')).to_be_visible()
        stale.reload()
        assert stale.locator('[name=max_runtimes]').input_value() == '4'
        # Check usage presentation with deterministic limits and elapsed-time samples.
        page.route('**/admin/runtime-usage', lambda route: route.fulfill(status=200, content_type='application/json', body=json.dumps({
            'period_hours': 24, 'metrics': {'status':'available', 'checked_at':None}, 'profiles': [{'id': 'fixture', 'name': 'Usage fixture', 'queued': 1,
              'running': 2, 'succeeded': 3, 'failed': 1, 'canceled': 0, 'run_seconds': 45,
              'completed_samples': 3, 'active_cpu_limit_millis': 2000, 'active_memory_limit_mib': 2048, 'actual_cpu_millis': 340, 'actual_memory_mib': 456, 'metrics_samples':2}]})))
        nav.get_by_role('link', name='Overview').click()
        page.locator('#runtime-usage-refresh').click()
        row = page.locator('#runtime-usage-rows tr').filter(has_text='Usage fixture')
        expect(row).to_contain_text('45 s (3)')
        expect(row).to_contain_text('2000 mCPU')
        expect(row).to_contain_text('2048 MiB')
        expect(row).to_contain_text('340 mCPU')
        expect(row).to_contain_text('456 MiB')
        expect(page.locator('#runtime-metrics-status')).to_have_text('Metrics available')
        page.route('**/admin/runtime/diagnostics', lambda route: route.fulfill(status=200,
            content_type='application/json', body=json.dumps({'id':'test-probe','status':'passed',
              'stages':{'environment':'passed','python':'passed'}})))
        nav.get_by_role('link', name='Package registries').click()
        page.locator('#runtime-diagnostics [name=pip_package]').fill('pandas')
        page.locator('#runtime-diagnostics button[type=submit]').click()
        expect(page.locator('#runtime-diagnostics-status')).to_have_text('Package registry test passed.')
        expect(page.locator('#runtime-diagnostics-stages')).to_contain_text('Python registry · Passed')
        nav.get_by_role('link', name='Runtime profiles').click()
        page.locator('#bounds-open').click()
        page.locator('[name=cpu_millis_0]').fill('1500')
        page.locator('#bounds-form [type=submit]').click()
        expect(page.locator('#bounds-dialog')).not_to_be_visible()
        page.get_by_role('button', name='Add profile').click()
        editor = page.locator('#profile-dialog')
        expect(editor.locator('[name=id]')).to_have_count(0)
        expect(editor.locator('[name=cpu_millis]')).to_have_value('1500')
        editor.locator('[name=pip_registry]').select_option('analytics')
        editor.locator('[name=npm_registry]').select_option('frontend')
        assert editor.locator('.profile-resources input').evaluate_all('nodes => new Set(nodes.map(n=>n.offsetTop)).size') == 1
        for width in (375, 640, 1280):
            page.set_viewport_size({'width':width, 'height':720})
            assert editor.evaluate('d => d.scrollWidth <= d.clientWidth')

        editor.locator('[name=name]').fill('Browser test profile')
        editor.get_by_label('Selected workspaces', exact=True).check()
        editor.locator('#profile-workspace-search').fill('Profile workspace')
        editor.get_by_role('button', name='Profile workspace · alice').click()
        editor.get_by_role('button', name='Save', exact=True).click()
        expect(page.locator('#profile-status')).to_have_text('Profile saved.')
        card = page.locator('.runtime-profile-card').filter(has_text='Browser test profile')
        expect(card).to_contain_text('analytics')
        page.locator('#bounds-open').click()
        page.locator('[name=cpu_millis_0]').fill('2000')
        page.locator('#bounds-form [type=submit]').click()
        expect(page.locator('#bounds-error')).to_contain_text('Browser test profile')
        page.locator('#bounds-cancel').click()
        card.get_by_role('button', name='Edit').click()
        expect(editor.locator('[name=npm_registry]')).to_have_value('frontend')
        expect(editor.locator('[name=pip_registry]')).to_have_value('analytics')
        assert len(editor.locator('#profile-id').inner_text().split()[-1]) == 36
        expect(editor.locator('#profile-workspace-selected .profile-workspace-item')).to_have_count(1)
        editor.get_by_role('button', name='Save', exact=True).click()
        expect(page.locator('#profile-status')).to_have_text('Profile saved.')
        page.once('dialog', lambda dialog: dialog.accept())
        card.get_by_role('button', name='Delete').click()
        expect(page.locator('#profile-status')).to_have_text('Profile deleted.')
        page.set_viewport_size({'width': 375, 'height': 700})
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        page.locator('#nav-toggle').click()
        expect(page.locator('#mobile-navigation').get_by_role('link', name='System settings')).to_be_visible()
        user = browser.new_page(http_credentials={'username': 'alice', 'password': 'pw'})
        user.goto(host + '/')
        assert user.get_by_role('link', name='Admin console').count() == 0
        assert user.goto(host + '/admin/system').status == 403
        browser.close()
    print('Chromium system settings, restricted runtime profile editing, permissions, and mobile navigation passed.')


if __name__ == '__main__':
    main()

"""Chromium tab docking regression against a dedicated migrated PostgreSQL test DB."""
import os
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright
from smoke import app, db, serve

def main():
    host = serve(app)
    os.environ['PUBLIC_ORIGIN'] = host
    with db() as connection:
        storage = connection.execute("INSERT INTO personal_storage(owner_id,name) VALUES ('alice','Tabs test') RETURNING id").fetchone()['id']
        urls = []
        for title in ('First chat', 'Second chat'):
            sid = connection.execute('INSERT INTO analysis_session(owner_id,storage_id,title) VALUES (%s,%s,%s) RETURNING id', ('alice', storage, title)).fetchone()['id']
            run = connection.execute("INSERT INTO analysis_run(session_id,storage_id,request_key,prompt,status,answer) VALUES (%s,%s,%s,%s,'succeeded',%s) RETURNING id", (sid, storage, uuid4(), 'Question', 'Answer')).fetchone()['id']
            connection.execute("INSERT INTO run_preview(run_id,path,kind,body) VALUES (%s,'result.md','markdown',%s)", (run, b'# Result'))
            urls.append('/sessions/' + str(sid))

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get('CHROMIUM_PATH') or None, args=['--no-sandbox'])
        page = browser.new_page(http_credentials={'username': 'alice', 'password': 'pw'}, viewport={'width': 1560, 'height': 900})
        def check_chat_width():
            widths = page.evaluate("""() => {
                const width = selector => document.querySelector(selector).clientWidth;
                return {pane:width('.terminal'), messages:width('#turns'), answer:width('.delta.prose'),
                        composer:width('.composer-dock'), overflow:document.documentElement.scrollWidth-innerWidth};
            }""")
            assert widths['overflow'] <= 1, widths
            assert widths['pane'] == widths['composer'], widths
            assert widths['pane'] - 32 <= widths['messages'] == widths['answer'], widths

        page.goto(host + '/')
        assert page.locator('.new-chat .composer-dock').evaluate(
            'dock => dock.clientWidth <= 44 * parseFloat(getComputedStyle(document.documentElement).fontSize)')
        page.goto(host + urls[0])
        expect(page.locator('#artifact-panel')).to_be_visible()
        check_chat_width()
        page.locator('#open-share').click()
        expect(page.locator('#share-dialog')).to_be_visible()
        expect(page.locator('#cancel-share')).to_be_focused()
        page.keyboard.press('Escape')
        expect(page.locator('#share-dialog')).to_be_hidden()
        expect(page.locator('#open-share')).to_be_focused()
        page.locator('#close-preview').click()
        expect(page.locator('#artifact-panel')).to_be_hidden()
        check_chat_width()
        page.locator('#sidebar-toggle').click()
        for width in (1920, 1280, 390, 1560):
            page.set_viewport_size({'width': width, 'height': 900})
            check_chat_width()
        page.locator('#sidebar-toggle').click()
        for url in reversed(urls):
            page.goto(host + url)
        target = page.locator('#chat-workbench')
        box = target.bounding_box()
        page.locator('.conversation-tabs .tab-strip [data-url="' + urls[1] + '"]').drag_to(target, target_position={'x': int(box['width'] - 15), 'y': int(box['height'] / 2)})
        expect(page.locator('.session-pane')).to_have_count(2)
        # Only each pane may offer sharing. The host form still targets the original chat.
        expect(page.locator('.share-chat')).to_be_hidden()
        for url in urls:
            pane = page.frame_locator(f'.session-pane[data-url="{url}"] iframe')
            expect(pane.locator('.share-chat')).to_be_visible()
            expect(pane.locator('.share-chat')).to_have_attribute('action', url + '/share')
        expect(page.locator('#artifact-panel')).to_be_visible()
        target = page.locator('.session-pane[data-url="' + urls[0] + '"]')
        box = target.bounding_box()
        page.locator('#artifact-panel h2').drag_to(target, target_position={'x': int(box['width'] * .35), 'y': int(box['height'] * .5)})
        tree = page.evaluate("JSON.parse(sessionStorage.getItem('workspace.tabs.alice')).tree")
        def preview_branch(node):
            if isinstance(node, str):
                return None
            if '@preview' in (node['a'], node['b']):
                return node
            return preview_branch(node['a']) or preview_branch(node['b'])
        branch = preview_branch(tree)
        assert branch and branch['axis'] == 'x' and branch['a'] == '@preview', branch
        browser.close()
    print('PASS preview center-left docking')


if __name__ == '__main__':
    main()

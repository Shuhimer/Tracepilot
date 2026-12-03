"""Check per-run cancellation in Chromium against a dedicated migrated database."""
import os
from uuid import uuid4

from playwright.sync_api import sync_playwright, expect
from smoke import app, db, serve


def main():
    host = serve(app)
    os.environ['PUBLIC_ORIGIN'] = host
    with db() as c:
        storage = c.execute("INSERT INTO personal_storage(owner_id) VALUES ('alice') RETURNING id").fetchone()['id']
        session = c.execute("INSERT INTO analysis_session(owner_id,storage_id) VALUES ('alice',%s) RETURNING id", (storage,)).fetchone()['id']
        queued = c.execute("INSERT INTO analysis_run(storage_id,session_id,request_key,prompt,status) VALUES (%s,%s,%s,'queued prompt','queued') RETURNING id", (storage,session,uuid4())).fetchone()['id']
        running = c.execute("INSERT INTO analysis_run(storage_id,session_id,request_key,prompt,status) VALUES (%s,%s,%s,'running prompt','running') RETURNING id", (storage,session,uuid4())).fetchone()['id']
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get('CHROMIUM_PATH'), args=['--no-sandbox'])
        page = browser.new_page(http_credentials={'username':'alice','password':'pw'}, locale='en')
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.goto(f'{host}/sessions/{session}')
        prompt = page.locator('#compose textarea[name=prompt]')
        prompt.fill('unsent draft')
        queued_turn = page.locator(f'#run-{queued}')
        running_turn = page.locator(f'#run-{running}')

        # A failed request remains actionable even as polling replaces turn markup.
        failure_url = f'**/runs/{queued}/cancel'
        page.route(failure_url, lambda route: route.fulfill(status=503, body='unavailable'))
        queued_turn.get_by_role('button', name='Stop').click()
        expect(queued_turn.locator('.run-status')).to_contain_text('Could not stop. Try again.')
        page.wait_for_timeout(1600)
        expect(queued_turn.locator('.run-status')).to_contain_text('Could not stop. Try again.')
        page.unroute(failure_url)
        queued_turn.get_by_role('button', name='Stop').click()
        expect(queued_turn.locator('.run-status')).to_contain_text('Canceled', timeout=5000)
        assert prompt.input_value() == 'unsent draft'
        expect(queued_turn.get_by_role('button', name='Stop')).to_have_count(0)

        running_turn.get_by_role('button', name='Stop').click()
        expect(running_turn.locator('.run-status')).to_contain_text('Stopping…')
        page.wait_for_timeout(1600)
        expect(running_turn.locator('.run-status')).to_contain_text('Stopping…')
        expect(running_turn.get_by_role('button', name='Stop')).to_have_count(0)
        assert prompt.input_value() == 'unsent draft'
        with db() as c:
            assert c.execute('SELECT status,cancel_requested FROM analysis_run WHERE id=%s',(running,)).fetchone() == {'status':'running','cancel_requested':True}
            c.execute("UPDATE analysis_run SET status='canceled' WHERE id=%s",(running,))
        expect(running_turn.locator('.run-status')).to_contain_text('Canceled', timeout=5000)
        assert prompt.input_value() == 'unsent draft'
        # A failed turn can seed a new request without discarding a draft or sending it.
        with db() as c:
            failed = c.execute("""INSERT INTO analysis_run(storage_id,session_id,request_key,prompt,status)
                                  VALUES (%s,%s,%s,'inspect the workbook','failed') RETURNING id""",
                               (storage, session, uuid4())).fetchone()['id']
        page.reload()
        prompt.fill('keep this note')
        page.locator(f'#run-{failed} .reuse-prompt').click()
        expect(prompt).to_have_value('keep this note\n\ninspect the workbook')
        expect(prompt).to_be_focused()
        assert page.locator('.turn').count() == 3
        assert not errors, errors
        browser.close()
    print('Chromium cancellation, polling, error retry, and draft preservation passed.')


if __name__ == '__main__':
    main()

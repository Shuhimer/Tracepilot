"""Queue position and background completion notices in Chromium against a migrated database."""
import os
from uuid import uuid4

from playwright.sync_api import sync_playwright, expect
from smoke import app, db, serve

# Pretend the tab is in the background and record notifications instead of showing them.
HIDDEN_TAB = """
Object.defineProperty(document, 'hidden', {configurable: true, get: () => window.__hidden === true});
window.__notes = [];
window.Notification = class { constructor(title, options) { window.__notes.push([title, options.body]); }
  static get permission() { return window.__permission || 'default'; }
  static requestPermission() { window.__permission = 'granted'; return Promise.resolve('granted'); } };
"""


def run(c, storage, session, status, minutes):
    return c.execute("""INSERT INTO analysis_run(storage_id,session_id,request_key,prompt,status,created_at)
        VALUES (%s,%s,%s,%s,%s,now()-make_interval(mins=>%s)) RETURNING id""",
        (storage, session, uuid4(), status + " prompt", status, minutes)).fetchone()["id"]


def main():
    host = serve(app)
    os.environ["PUBLIC_ORIGIN"] = host
    with db() as c:
        first, second = (c.execute("INSERT INTO personal_storage(owner_id) VALUES ('alice') RETURNING id").fetchone()["id"]
                         for _ in range(2))
        chat, other = (c.execute("INSERT INTO analysis_session(owner_id,storage_id,title) VALUES ('alice',%s,'Sales check') RETURNING id",
                                 (storage,)).fetchone()["id"] for storage in (first, second))
        expired = c.execute("""INSERT INTO analysis_session(owner_id,storage_id,expires_at)
            VALUES ('alice',%s,now()-interval '1 hour') RETURNING id""", (first,)).fetchone()["id"]
        run(c, first, expired, "queued", 5)
        running = run(c, first, chat, "running", 4)
        waiting = run(c, first, chat, "queued", 3)
        elsewhere = run(c, second, other, "queued", 2)
        last = run(c, first, chat, "queued", 1)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH"), args=["--no-sandbox"])
        page = browser.new_page(http_credentials={"username": "alice", "password": "pw"}, locale="en")
        page.add_init_script(HIDDEN_TAB)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"{host}/sessions/{chat}")
        page.goto(f"{host}/jobs")
        page.locator(f'a[href$="#run-{waiting}"]').click()
        expect(page.locator(f"#run-{waiting}")).to_be_visible()
        expect(page.locator("#jump-latest")).to_be_visible()
        page.locator("#jump-latest").click()
        expect(page.locator(f"#run-{last}")).to_be_visible()
        # Busy workspaces cannot compete for another slot.
        expect(page.locator(f"#run-{waiting} .run-status")).to_contain_text("1 ahead")
        expect(page.locator(f"#run-{last} .run-status")).to_contain_text("3 ahead")
        page.goto(f"{host}/sessions/{other}")
        expect(page.locator(f"#run-{elsewhere} .run-status")).not_to_contain_text("ahead")

        page.goto(f"{host}/sessions/{chat}")
        offer = page.get_by_role("button", name="Notify me when it finishes")
        expect(offer).to_be_visible()
        offer.click()
        expect(offer).to_be_hidden()
        title = page.title()
        page.evaluate("() => { window.__hidden = true; }")
        with db() as c:
            c.execute("UPDATE analysis_run SET status='succeeded',answer='done',finished_at=now() WHERE id=%s", (running,))
            c.execute("UPDATE analysis_run SET status='failed',failure_reason='broken',finished_at=now() WHERE id=%s", (waiting,))
        # Background polling is slow on purpose; the page's CSP also rules out wait_for_function.
        for _ in range(60):
            notes = page.evaluate("() => window.__notes")
            if len(notes) >= 2:
                break
            page.wait_for_timeout(500)
        assert ["Analysis finished", "Sales check"] in notes and ["Analysis failed", "Sales check"] in notes, notes
        assert page.title() == "● " + title, page.title()
        page.evaluate("() => { window.__hidden = false; document.dispatchEvent(new Event('visibilitychange')); }")
        assert page.title() == title
        assert not errors, errors
        browser.close()
    print("Queue position and background completion notices passed.")


if __name__ == "__main__":
    main()

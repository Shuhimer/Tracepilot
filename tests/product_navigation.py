"""Keyboard and role boundaries for the command palette and first analysis."""
import os

from playwright.sync_api import expect, sync_playwright

from smoke import app, db, serve


def text_contrast(page, selector):
    # WCAG relative luminance for the product shell's opaque sRGB text/backgrounds.
    rows = page.locator(selector).evaluate_all("""elements => {
      function luminance(rgb) {
        const [r,g,b] = rgb.match(/[0-9.]+/g).map(x => Number(x) / 255)
          .map(c => c <= .04045 ? c / 12.92 : ((c + .055) / 1.055) ** 2.4);
        return .2126*r + .7152*g + .0722*b;
      }
      return elements.filter(el => el.getClientRects().length).map(el => {
        let parent = el;
        while (getComputedStyle(parent).backgroundColor === 'rgba(0, 0, 0, 0)') parent = parent.parentElement;
        const x = luminance(getComputedStyle(el).color), y = luminance(getComputedStyle(parent).backgroundColor);
        return [el.textContent, (Math.max(x,y)+.05) / (Math.min(x,y)+.05)];
      });
    }""")
    assert rows and all(value >= 4.5 for _, value in rows), [r for r in rows if r[1]<4.5]


def main():
    host = serve(app)
    os.environ["PUBLIC_ORIGIN"] = host
    with db() as c:
        sid = c.execute("INSERT INTO personal_storage(owner_id) VALUES ('alice') RETURNING id").fetchone()["id"]
        c.execute("INSERT INTO workspace_share VALUES (%s,'bob','editor')", (sid,))
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH"), args=["--no-sandbox"])
        for owner,width,theme in [("alice",1280,"light"),("bob",320,"dark"),("operator",390,"light")]:
            page = browser.new_page(http_credentials={"username":owner,"password":"pw"},
                viewport={"width":width,"height":760},locale="en-US",color_scheme=theme)
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            assert page.goto(host + ("/" if owner=="operator" else f"/?space={sid}")).ok
            trigger = page.locator("#command-open")
            expect(trigger).to_have_accessible_name("Commands")
            expect(page.locator("#first-analysis button")).to_have_count(2)
            text_contrast(page, "#first-analysis button, #command-open, .app-nav .nav-section")
            page.keyboard.press("Control+Shift+p")
            palette = page.locator("#command-palette")
            query = palette.get_by_role("combobox", name="Search commands")
            expect(query).to_be_focused()
            assert palette.evaluate("d => d.scrollWidth<=d.clientWidth && d.offsetHeight<innerHeight")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            text_contrast(page, "#command-options span, #command-options small, #command-palette footer")
            expect(palette.locator('[data-url="/admin/accounts"]')).to_have_count(int(owner=="operator"))
            expect(palette.locator('[data-url$="/preferences"]')).to_have_count(int(owner=="alice"))
            expect(palette.locator('[data-url$="/memory"][data-url^="/storage/"]')).to_have_count(int(owner!="operator"))
            query.fill("zzzz")
            expect(palette.get_by_role("status")).to_be_visible()
            page.keyboard.press("Enter")
            expect(query).to_be_focused()
            query.fill("")
            active = query.get_attribute("aria-activedescendant")
            page.keyboard.press("ArrowUp")
            assert query.get_attribute("aria-activedescendant") != active
            page.keyboard.press("ArrowDown")
            expect(query).to_have_attribute("aria-activedescendant", active)
            page.keyboard.press("Escape")
            trigger.click()
            page.keyboard.press("Escape")
            expect(trigger).to_be_focused()
            page.locator("[data-start-example]").click()
            prompt = page.locator("#compose textarea")
            expect(prompt).to_be_focused()
            assert "154" in prompt.input_value()
            expect(page.locator("[data-start-example]")).to_be_disabled()
            prompt.fill("")
            page.locator("[data-start-upload]").click()
            expect(page.locator("#chat-upload")).to_be_visible()
            page.keyboard.press("Escape")
            trigger.click()
            query.fill("My skills")
            page.keyboard.press("Enter")
            expect(page).to_have_url(host+"/settings/skills")
            expect(page.locator("#desktop-nav a[href^='/admin/']")).to_have_count(0)
            if owner != "operator":
                expect(page.locator(".return-work")).to_have_attribute("href", host+f"/?space={sid}")
            assert not errors, errors
            page.close()
        browser.close()
    print("Keyboard navigation, contrast, accessible names, onboarding and role filters passed.")


if __name__=="__main__":
    main()

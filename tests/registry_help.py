"""Check the localized registry guides and their examples on a disposable database."""
import os
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright
from smoke import app, serve
from service.runtime_registries import validate_content


def check_examples(guide):
    blocks = guide.locator('pre code.language-ini')
    expect(blocks).to_have_count(4)
    examples = set()
    for block in blocks.all():
        expect(block).to_be_visible()
        content = block.inner_text()
        kind = 'pip' if content.startswith('[global]') else 'npm'
        url = validate_content(kind, content)
        examples.add((kind, urlsplit(url).scheme))
    assert examples == {('pip', 'https'), ('pip', 'http'), ('npm', 'https'), ('npm', 'http')}, examples


def check_guide(page, mobile):
    form = page.locator('#registry-form')
    toggle = page.locator('[aria-controls="registry-help"]')
    guide = page.locator('#registry-help')
    alias = form.locator('[name=alias]')
    config = form.locator('textarea')
    draft = '[global]\nindex-url = https://mirror.example.org/simple/'
    alias.fill('draft')
    config.fill(draft)
    expect(guide).to_be_hidden()
    toggle.click()
    expect(guide).to_be_visible()
    expect(page.locator('#registry-help:modal')).to_have_count(int(mobile))
    assert guide.evaluate("""dialog => {
        const rect = dialog.getBoundingClientRect();
        return rect.left >= 0 && rect.right <= innerWidth && dialog.scrollWidth <= dialog.clientWidth;
    }"""), page.viewport_size
    check_examples(guide)
    if mobile:
        guide.locator('.guide-close').click()
    else:
        page.keyboard.press('Escape')
    expect(guide).to_be_hidden()
    expect(toggle).to_be_focused()
    expect(alias).to_have_value('draft')
    expect(config).to_have_value(draft)


def main():
    host = serve(app)
    os.environ['PUBLIC_ORIGIN'] = host
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get('CHROMIUM_PATH'), args=['--no-sandbox'])
        for locale, term in [('en', 'registry'), ('ko', '저장소'), ('ja', 'レジストリ')]:
            page = browser.new_page(http_credentials={'username': 'operator', 'password': 'pw'},
                                    locale=locale, viewport={'width': 1440, 'height': 900})
            page.set_default_timeout(8000)
            page.goto(host + '/admin/system#registries')
            expect(page.locator('html')).to_have_attribute('lang', locale)
            page.locator('#registry-add').click()
            check_guide(page, mobile=False)
            expect(page.locator('#registry-help .guide-content')).to_contain_text(term)
            page.set_viewport_size({'width': 320, 'height': 640})
            check_guide(page, mobile=True)
            page.close()
            print('Registry guide passed on desktop and mobile', locale)
        browser.close()


if __name__ == '__main__':
    main()

"""Validate every bundled help document without contacting a provider."""
from html import unescape
import json
import re
from pathlib import Path

from smoke import app
from service.app import guide_markdown
from service.i18n import SUPPORTED


def main():
    root = Path(app.root_path) / 'templates' / 'guides'
    examples = {}
    for lang in SUPPORTED:
        for topic in ('servers','agents','models','skills','profile','tools','bounds','registry'):
            path = root / lang / (topic + '.md')
            html = guide_markdown(path.read_text(encoding='utf-8'))
            assert html.count('<h4>') >= 2 and '<li>' in html, path
            assert '**' not in html and '```' not in html, path
            if topic in ('servers','agents'):
                blocks = re.findall(r'<code class="language-json">(.*?)</code>', html, re.S)
                assert len(blocks) == 1, path
                config = json.loads(unescape(blocks[0]))
                assert config == examples.setdefault(topic, config), path
    assert '<script>' not in guide_markdown('<script>alert(1)</script>')
    print('All help translations, headings, steps, JSON examples and escaping passed.')


if __name__ == '__main__':
    main()

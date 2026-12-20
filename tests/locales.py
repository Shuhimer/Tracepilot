"""Offline checks for browser negotiation, request isolation, and translation catalogs."""
import ast
import json
from pathlib import Path
from string import Formatter

from flask import Flask
from jinja2 import Environment, nodes

from service.i18n import SUPPORTED, get_language, init_app, messages, tr


def fields(text):
    return sorted(key for _, key, _, _ in Formatter().parse(text) if key is not None)


def unused_keys(keys):
    # Include constants used indirectly (e.g. chart labels and status maps).
    service = Path(__file__).resolve().parents[1] / "service"
    referenced = set()
    for path in service.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        referenced.update(node.value for node in ast.walk(tree)
                          if isinstance(node, ast.Constant) and isinstance(node.value, str))
    env = Environment()
    for path in (service / "templates").rglob("*.html"):
        tree = env.parse(path.read_text(encoding="utf-8"))
        referenced.update(node.value for node in tree.find_all(nodes.Const) if isinstance(node.value, str))
    scripts = "\n".join(path.read_text(encoding="utf-8") for path in service.rglob("*.js"))
    return {key for key in keys - referenced if not any(
        quote + key.replace("\\", "\\\\").replace(quote, "\\" + quote) + quote in scripts
        for quote in ("'", '"', "`"))}


def main():
    app = Flask(__name__)
    init_app(app)

    @app.get("/")
    def index():
        return tr("Message")

    client = app.test_client()
    for preference, expected in [
        ("", "en"), ("fr-FR", "en"), ("ko-KR", "ko"), ("ja-JP", "ja"),
        ("ja-JP, en;q=0.8", "ja"), ("ko, en", "ko"), ("ko;q=0, en", "en"),
    ]:
        response = client.get("/", headers={"Accept-Language": preference})
        assert response.headers["Content-Language"] == expected
        assert response.text == messages(expected).get("Message", "Message")
        assert get_language() == "en"
    client.set_cookie("tp_lang", "ja")
    assert client.get("/", headers={"Accept-Language": "ko"}).text == "メッセージ"
    client.set_cookie("tp_lang", "unknown")
    assert client.get("/", headers={"Accept-Language": "ko"}).text == "메시지"
    assert client.get("/assets/locales/unknown.js").status_code == 404
    keys = set(messages("ko"))
    for language in SUPPORTED:
        if language == "en":
            continue
        catalog = messages(language)
        assert set(catalog) == keys
        for key, translation in catalog.items():
            assert translation and fields(key) == fields(translation), (language, key)
        response = client.get(f"/assets/locales/{language}.js")
        assert json.loads(response.text.removeprefix("window.tpMessages=").removesuffix(";")) == catalog
    unused = unused_keys(keys)
    assert not unused, f"Unused translations: {sorted(unused)}"
    print(f"Verified language negotiation and {len(keys)} translations in each catalog.")


if __name__ == "__main__":
    main()

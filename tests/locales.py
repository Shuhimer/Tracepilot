"""Offline checks for browser negotiation, request isolation, and translation catalogs."""
import json
from string import Formatter

from flask import Flask

from service.i18n import SUPPORTED, get_language, init_app, messages, tr


def fields(text):
    return sorted(key for _, key, _, _ in Formatter().parse(text) if key is not None)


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
    print(f"Verified language negotiation and {len(keys)} translations in each catalog.")


if __name__ == "__main__":
    main()

"""Request-scoped interface language shared by the web app and workers."""
from contextvars import ContextVar
from functools import lru_cache
import json
from pathlib import Path

SUPPORTED = ("en", "ko", "ja")
_language = ContextVar("tracepilot_language", default="en")


def get_language():
    return _language.get()


def set_language(code):
    return _language.set(code if code in SUPPORTED else "en")


@lru_cache(maxsize=len(SUPPORTED))
def messages(language):
    if language == "en" or language not in SUPPORTED:
        return {}
    path = Path(__file__).parent / "static" / "locales" / f"{language}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def tr(english):
    return messages(get_language()).get(english, english)


def negotiate(languages):
    # Match regional variants while honoring explicit exclusions and priorities.
    priorities = {}
    wildcard = (0, 0)
    for index, (tag, quality) in enumerate(languages):
        priority = (quality, -index)
        base = tag.partition("-")[0].lower()
        if base == "*":
            wildcard = priority
        elif base in SUPPORTED:
            priorities[base] = max(priority, priorities.get(base, (0, 0)))
    best = max(SUPPORTED, key=lambda lang: priorities.get(lang, wildcard))
    return best if priorities.get(best, wildcard)[0] > 0 else "en"


def init_app(app):
    from flask import Response, abort, g, request

    @app.before_request
    def choose_language():
        preference = request.cookies.get("tp_lang")
        g.ui_preference = preference if preference in SUPPORTED else "auto"
        code = preference if preference in SUPPORTED else negotiate(request.accept_languages)
        g.language_token = set_language(code)

    @app.teardown_request
    def release_language(_error):
        token = g.pop("language_token", None)
        if token is not None:
            _language.reset(token)

    @app.context_processor
    def language_context():
        return {"tr": tr, "ui_lang": get_language(), "ui_preference": g.ui_preference}

    @app.after_request
    def language_headers(response):
        if request.endpoint != "static" and response.mimetype in ("application/json", "text/html", "text/plain"):
            response.headers["Content-Language"] = get_language()
            response.vary.add("Accept-Language")
            response.vary.add("Cookie")
        return response

    @app.get("/assets/locales/<language>.js")
    def locale_script(language):
        if language not in SUPPORTED or language == "en":
            abort(404)
        return Response("window.tpMessages=" + json.dumps(messages(language)) + ";",
                        mimetype="application/javascript")

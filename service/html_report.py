"""Render an offline HTML report. Pass a JSON object on stdin; HTML goes to stdout."""
import json
import os
import sys
from html import escape
from pathlib import Path

try:
    from .i18n import tr, set_language, get_language
except ImportError:  # Also supports direct execution as a script.
    from i18n import tr, set_language, get_language


def text(value):
    return escape(str(value)) if value is not None else ""


def render(report):
    title = text(report["title"])
    body = [f"<h1>{title}</h1>"]
    if report.get("summary"):
        body.append(f'<p>{text(report["summary"])}</p>')
    for section in report.get("sections", []):
        body.append(f'<section><h2>{text(section["heading"])}</h2>')
        if section.get("text"):
            body.append(f'<p>{text(section["text"])}</p>')
        if section.get("columns"):
            headers = "".join(f"<th>{text(col)}</th>" for col in section["columns"])
            body.append(f"<table><thead><tr>{headers}</tr></thead><tbody>")
            for row in section.get("rows", []):
                if len(row) != len(section["columns"]):
                    raise ValueError("Table row length differs from the column count")
                body.append("<tr>" + "".join(f"<td>{text(cell)}</td>" for cell in row) + "</tr>")
            body.append("</tbody></table>")
        body.append("</section>")
    if report.get("sources"):
        body.append(f"<footer><h2>{text(tr('Sources'))}</h2><ul>")
        body.extend(f"<li>{text(source)}</li>" for source in report["sources"])
        body.append("</ul></footer>")
    style = Path(__file__).with_name("static").joinpath("html-report.css").read_text()
    return (f'<!doctype html><html lang="{text(get_language())}"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1"><title>{title}</title>'
            f'<style>{style}</style></head><body><main class="html-report">{"".join(body)}</main></body></html>')


if __name__ == "__main__":
    set_language(os.environ.get("TRACEPILOT_LANGUAGE", "en"))
    print(render(json.load(sys.stdin)))

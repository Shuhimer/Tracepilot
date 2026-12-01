"""Recover reviewable output when a report request produced Markdown only."""
from decimal import Decimal
import math
import re

import mistune

from .charts import chart_view
from .i18n import tr
from .report_schema import parse_report_json

parse = mistune.create_markdown(renderer="ast", plugins=["table"])
REQUEST = re.compile(r"보고서|리포트|차트|그래프|시각화|レポート|報告書|チャート|グラフ|可視化|/report|/chart|\breport\b|\bchart\b|\bgraph\b", re.I)
NUMBER = re.compile(r"[+-]?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?")


def cell_text(node):
    return node.get("raw", "") + "".join(cell_text(child) for child in node.get("children", ()))


def chart_numbers(rows, index):
    numbers = []
    has_measurement = False
    for row in rows:
        value = row[index].strip()
        if not value:
            numbers.append(None)
            continue
        if not NUMBER.fullmatch(value):
            return None
        digits = value.replace(",", "")
        number = float(digits)
        if not math.isfinite(number) or abs(number) >= 2**53:
            return None
        # Keep the original text when its decimal value would change in JSON.
        if Decimal(str(number)) != Decimal(digits):
            return None
        numbers.append(int(number) if number.is_integer() else number)
        has_measurement = True
    return numbers if has_measurement else None


def answer_report(answer, prompt, validate):
    title = tr('Analysis results')
    for token in parse(answer):
        kind = token["type"]
        if kind == "heading":
            title = cell_text(token)
        if kind == "block_code" and token.get("attrs", {}).get("info", "").strip() == "json":
            try:
                doc = parse_report_json(token["raw"])
            except (ValueError, RecursionError):
                continue
            if validate(doc):
                return {key:doc[key] for key in ("title","columns","rows","chart") if key in doc and (key!="chart" or isinstance(doc[key],dict))}
        if kind != "table":
            continue
        head, body = token["children"]
        columns = [cell_text(cell) for cell in head["children"]]
        rows = [[cell_text(cell) for cell in row["children"]] for row in body["children"]]
        doc = dict(title=title, columns=columns, rows=rows)
        if not validate(doc) or not rows:
            continue
        chart_type = "line" if re.search("추이|선형|선 차트|推移|折れ線|line", prompt, re.I) else "bar"
        for index in range(1, len(columns)):
            numbers = chart_numbers(rows, index)
            if numbers is None:
                continue
            chart_rows = [row[:index] + [number] + row[index + 1:] for row, number in zip(rows, numbers)]
            chart = {"type": chart_type, "x": columns[0], "y": columns[index]}
            candidate = dict(doc, rows=chart_rows, chart=chart)
            if "error" not in chart_view(candidate):
                return candidate
        return doc

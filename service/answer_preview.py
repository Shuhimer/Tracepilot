"""Recover reviewable output when a report request produced Markdown only."""
from .i18n import tr
from .report_schema import parse_report_json
import math
import re

import mistune

parse = mistune.create_markdown(renderer="ast", plugins=["table"])
REQUEST = re.compile(r"보고서|리포트|차트|그래프|시각화|レポート|報告書|チャート|グラフ|可視化|/report|/chart|\breport\b|\bchart\b|\bgraph\b", re.I)


def cell_text(node):
    return node.get("raw", "") + "".join(cell_text(child) for child in node.get("children", ()))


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
        for index in range(1,len(columns)):
            values=[row[index].strip() for row in rows]
            if not all(re.fullmatch(r"[+-]?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?",value) for value in values):
                continue
            numbers=[float(value.replace(",","")) for value in values]
            if not all(math.isfinite(n) and abs(n)<2**53 for n in numbers): continue
            for row,n in zip(rows,numbers): row[index]=int(n) if n.is_integer() else n
            doc["chart"]={"type":"line" if re.search("추이|선형|선 차트|推移|折れ線|line",prompt,re.I) else "bar","x":columns[0],"y":columns[index]}
            break
        return doc

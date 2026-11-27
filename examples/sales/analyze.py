"""Aggregate the adjacent sample CSV and produce a workspace report."""
import csv
import json
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

root = Path(__file__).resolve().parent
monthly = defaultdict(int)
with (root / "sales.csv").open(encoding="utf-8", newline="") as source:
    for sale in csv.DictReader(source):
        monthly[sale["month"]] += int(sale["revenue_krw"])

rows = []
previous = None
for month, revenue in sorted(monthly.items()):
    change = revenue - previous if previous is not None else None
    growth = f"{Decimal(change) * 100 / previous:+.1f}%" if previous else "—"
    rows.append([month, revenue, change, growth])
    previous = revenue

report = {"title": "2026년 1분기 월별 매출 분석", "columns": ["월", "매출(원)", "전월 대비 증감(원)", "전월 대비 증감률"], "rows": rows}
(root / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
first, last = rows[0], rows[-1]
print(f"분석 기간 {first[0]} ~ {last[0]} · 총매출 {sum(monthly.values()):,}원")
print(f"마지막 달 매출 {last[1]:,}원 · 첫 달 대비 {last[1] - first[1]:+,}원")
if first[1]:
    print(f"기간 매출 변화율 {(last[1] / first[1] - 1) * 100:+.1f}%")

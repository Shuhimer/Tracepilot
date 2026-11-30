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

report = {"title": "Monthly sales analysis for Q1 2026", "columns": ["Month", "Revenue (KRW)", "Change from previous month (KRW)", "Change from previous month (%)"], "rows": rows}
(root / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
first, last = rows[0], rows[-1]
print(f"Period {first[0]} to {last[0]} · Total revenue KRW {sum(monthly.values()):,}")
print(f"Final month revenue KRW {last[1]:,} · Change from first month KRW {last[1] - first[1]:+,}")
if first[1]:
    print(f"Revenue change over period {(last[1] / first[1] - 1) * 100:+.1f}%")

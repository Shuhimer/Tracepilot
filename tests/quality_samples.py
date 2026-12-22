"""Calculate every built-in answer again from its files, and check that common mistakes are graded as wrong."""
import base64
from collections import Counter, defaultdict
import csv
from datetime import date, datetime, timedelta
from io import BytesIO, StringIO
import json
from pathlib import Path
import re
from statistics import mean, median

from openpyxl import load_workbook
from service.quality import grade

SAMPLES = {item["key"]: item for item in json.loads((Path(__file__).parents[1] / "service/quality_samples.json").read_text())}


def table(key, name, separator=","):
    return list(csv.DictReader(StringIO(SAMPLES[key]["files"][name]), delimiter=separator))


def sheets(key, name):
    return load_workbook(BytesIO(base64.b64decode(SAMPLES[key]["files"][name]["base64"]))).worksheets


def column(rows, name):
    return [int(row[name]) for row in rows]


def sums(rows, key, value):
    result = defaultdict(int)
    for row in rows:
        result[row[key]] += int(row[value])
    return result


def answers():
    """Yield the key, the correct answer and answers after a typical mistake."""
    rows = table("total", "sales.csv")
    yield "total", sum(column(rows, "revenue_krw")), [sum(column(rows[:-1], "revenue_krw"))]
    months = sums(table("growth", "sales.csv"), "month", "revenue_krw")
    yield "growth", f"{(months['2026-03'] / months['2026-01'] - 1) * 100:.1f}", [f"{(1 - months['2026-01'] / months['2026-03']) * 100:.1f}"]
    rows = table("duplicates", "orders.csv")
    orders = {row["order_id"]: int(row["amount"]) for row in rows if row["amount"]}
    yield "duplicates", f"{len(orders)}\n{sum(orders.values())}", [f"{len(rows)} orders, {sum(int(row['amount'] or 0) for row in rows)}"]
    regions, places = defaultdict(int), {row["store_id"]: row["region"] for row in table("join", "stores.csv")}
    for row in table("join", "sales.csv"):
        regions[places[row["store_id"]]] += int(row["revenue"])
    best = max(regions, key=regions.get)
    yield "join", f"{best}\n{regions[best]}", ["R1 550"]
    units = table("weighted", "units.csv")
    yield "weighted", f"{sum(int(u['unit_price']) * int(u['quantity']) for u in units) / sum(column(units, 'quantity')):.2f}", [mean(column(units, "unit_price"))]
    values = column(table("median", "deliveries.csv"), "minutes")
    yield "median", f"{median(values):g}", [round(mean(values), 1)]
    visits = table("distinct", "visits.csv")
    yield "distinct", len({row["customer_id"] for row in visits}), [len(visits), len({(row["customer_id"], row["channel"]) for row in visits})]
    orders = sums(table("status", "orders.csv"), "status", "amount")
    yield "status", orders["paid"], [sum(orders.values()), orders["paid"] + orders["refunded"]]
    rows = [(row["value"], int(re.sub(r"\D", "", row["value"]))) for row in table("amount_text", "contracts.csv")]
    yield "amount_text", sum(value for _, value in rows), [sum(value for text, value in rows if text.startswith("₩"))]
    rows, scale = table("units", "budget.csv"), {"원": 1, "천원": 1000, "백만원": 1000000}
    yield "units", sum(int(row["예산"]) * scale[row["단위"]] for row in rows), [sum(column(rows, "예산")), sum(column(rows, "예산")) * 1000]
    rows = [(re.sub(r"\D", "", row["date"]), row) for row in table("date_formats", "payments.csv")]
    yield "date_formats", sum(int(row["amount"]) for day, row in rows if day[:6] == "202603"), [
        sum(int(row["amount"]) for _, row in rows if row["date"].startswith("2026-03")), sum(int(row["amount"]) for _, row in rows)]
    rows = [(datetime.fromisoformat(row["sold_at"]), int(row["amount"])) for row in table("inclusive_end", "sales.csv")]
    yield "inclusive_end", sum(value for time, value in rows if time.year == 2026 and time.month in (2, 3)), [
        sum(value for time, value in rows if datetime(2026, 2, 1) <= time <= datetime(2026, 3, 31))]
    rows = [(datetime.fromisoformat(row["time_utc"]), int(row["amount"])) for row in table("time_zone", "events.csv")]
    yield "time_zone", sum(value for time, value in rows if (time + timedelta(hours=9)).date() == date(2026, 3, 1)), [
        sum(value for time, value in rows if (time + timedelta(hours=shift)).date() == date(2026, 3, 1)) for shift in (0, -9)]
    customers = {row["customer_id"] for row in table("no_orders", "customers.csv")}
    buyers = [row["customer_id"] for row in table("no_orders", "orders.csv")]
    yield "no_orders", len(customers - set(buyers)), [len(customers) - len(set(buyers)), len(set(buyers))]
    amounts = {row["order_id"]: int(row["amount"]) for row in table("fan_out", "orders.csv")}
    shipped = [row["order_id"] for row in table("fan_out", "shipments.csv")]
    yield "fan_out", sum(amounts[key] for key in set(shipped)), [sum(amounts[key] for key in shipped), sum(amounts.values())]
    rows = {row["month"]: int(row["revenue"]) for row in table("same_period", "monthly.csv")}
    now, full = (sum(value for month, value in rows.items() if month.startswith(year)) for year in ("2026", "2025"))
    before = sum(rows[f"2025-{month:02}"] for month in range(1, 5))
    yield "same_period", f"{(now / before - 1) * 100:.1f}", [f"{(now / full - 1) * 100:.1f}"]
    rows = table("overall_rate", "channels.csv")
    yield "overall_rate", f"{sum(column(rows, 'orders')) / sum(column(rows, 'sessions')) * 100:.2f}", [
        f"{mean(int(row['orders']) / int(row['sessions']) for row in rows) * 100:.2f}"]
    rows = table("top_share", "sales.csv")
    ranked = sorted(sums(rows, "product", "quantity").values(), reverse=True)
    yield "top_share", f"{sum(ranked[:3]) / sum(ranked) * 100:.1f}", [f"{sum(sorted(column(rows, 'quantity'))[-3:]) / sum(ranked) * 100:.1f}"]
    first, last = (int(row["signups"]) / int(row["visitors"]) * 100 for row in table("points", "funnel.csv"))
    yield "points", f"{last - first:.2f}", [f"{(last / first - 1) * 100:.2f}"]
    rows = table("moving_average", "daily.csv")
    windows = [(mean(column(rows[end - 6:end + 1], "visitors")), rows[end]["date"]) for end in range(6, len(rows))]
    assert sum(value == max(windows)[0] for value, _ in windows) == 1
    yield "moving_average", f"{max(windows)[0]:.1f}\n{max(windows)[1]}", [max(column(rows, "visitors"))]
    total, days = 0, []
    for row in table("cumulative", "daily.csv"):
        total += int(row["revenue"])
        days.append((row["date"], total))
    reached = next(index for index, (_, value) in enumerate(days) if value >= 10000000)
    yield "cumulative", "%s\n%s" % days[reached], ["%s %s" % days[reached - 1], "%s %s" % days[-1]]
    dates = defaultdict(set)
    for row in table("retention", "purchases.csv"):
        dates[row["customer_id"]].add(row["date"][:7])
    january = [months for months in dates.values() if min(months) == "2026-01"]
    anyone = [months for months in dates.values() if "2026-01" in months]
    yield "retention", f"{mean('2026-02' in months for months in january) * 100:.1f}", [
        f"{mean('2026-02' in months for months in anyone) * 100:.1f}", f"{mean(len(months) > 1 for months in january) * 100:.1f}"]
    rows = table("spelling", "stock.csv")
    yield "spelling", sum(int(row["quantity"]) for row in rows if row["product"].strip().casefold() == "apple"), [
        sum(int(row["quantity"]) for row in rows if row["product"] == "Apple"),
        sum(int(row["quantity"]) for row in rows if "apple" in row["product"].casefold())]
    sales, bands = column(table("tiers", "sellers.csv"), "sales"), ((0, 1e7, 3), (1e7, 2e7, 5), (2e7, 1e12, 8))
    yield "tiers", round(sum(max(0, min(value, high) - low) * rate for value in sales for low, high, rate in bands) / 100), [
        round(sum(value * next(rate for low, high, rate in bands if value <= high) for value in sales) / 100)]
    rates = {(row["month"], row["currency"]): int(row["krw_per_unit"]) for row in table("exchange", "rates.csv")}
    rows = table("exchange", "sales.csv")
    convert = lambda month: sum(int(row["amount"]) * rates.get((month or row["date"][:7], row["currency"]), 1) for row in rows)
    yield "exchange", convert(None), [convert("2026-03"), convert("2026-01")]
    files = SAMPLES["changed_columns"]["files"]
    parts = [sum(int(row.get("quantity") or row["qty"]) * int(row.get("price") or row["unit_price"]) for row in table("changed_columns", name)) for name in files]
    yield "changed_columns", sum(parts), [parts[0], parts[0] + parts[2]]
    orders = json.loads(SAMPLES["nested_json"]["files"]["orders.json"])
    worth = [(sum(item["quantity"] * item["price"] for item in order["items"]), order["discount_percent"]) for order in orders]
    yield "nested_json", round(sum(value * (100 - discount) for value, discount in worth) / 100), [
        sum(value for value, _ in worth), round(sum(value for value, _ in worth) * (100 - mean(discount for _, discount in worth)) / 100)]
    rows = [row["amount"] for row in table("decimal_comma", "invoices.csv", ";")]
    yield "decimal_comma", f"{sum(float(text.replace('.', '').replace(',', '.')) for text in rows):.2f}", [
        sum(int(re.sub(r"\D", "", text)) for text in rows)]
    sheet, = sheets("subtotals", "report.xlsx")
    rows = list(sheet.iter_rows(min_row=2, values_only=True))
    detail = [value for _, month, value in rows if month]
    assert len(detail) == 9
    yield "subtotals", round(mean(detail)), [round(mean(value for *_, value in rows))]
    halves = [sum(row[2] for row in sheet.iter_rows(min_row=5, values_only=True) if row[1] == "Support") for sheet in sheets("sheets", "hours.xlsx")]
    yield "sheets", sum(halves), halves


def main():
    checked = list(answers())
    assert Counter(key for key, *_ in checked) == Counter(list(SAMPLES)) and len(SAMPLES) == 30
    for key, right, mistakes in checked:
        item = SAMPLES[key]
        assert item["expected"] == str(right), (key, item["expected"], right)
        assert not grade(item["expected"], f"Result: {str(right).replace(chr(10), ' / ')}"), key
        for wrong in mistakes:
            assert grade(item["expected"], f"Result: {wrong}"), (key, "accepts", wrong)
        # Repeating the question or the file is not an answer.
        assert set(item["name"]) == set(item["prompt"]) == {"en", "ko", "ja"}
        text = "\n".join(content for content in item["files"].values() if isinstance(content, str))
        for prompt in item["prompt"].values():
            assert grade(item["expected"], prompt + "\n" + text), key
            assert all(name in prompt for name in item["files"]) or key == "changed_columns", key
    for language in ("en", "ko", "ja"):
        assert len({item["name"][language] for item in SAMPLES.values()}) == 30
    print("All 30 built-in answers match their files, and common mistakes are graded as wrong.")


if __name__ == "__main__":
    main()

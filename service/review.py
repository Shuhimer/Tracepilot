"""Compare published table versions without guessing ambiguous row identities."""
from decimal import Decimal, localcontext
import json
from .i18n import tr


def _numeric_delta(before, after):
    if type(before) not in (int, float) or type(after) not in (int, float):
        return None
    before, after = Decimal(str(before)), Decimal(str(after))
    if not before.is_finite() or not after.is_finite():
        return None
    # Align both coefficients and allow an extra digit for a carry.
    exponent = min(before.as_tuple().exponent, after.as_tuple().exponent)
    with localcontext() as context:
        context.prec = max(before.adjusted(), after.adjusted()) - exponent + 2
        return format(after - before, "+,f")


def compare_reports(previous, current):
    if previous is None:
        return None
    changes = []
    total = 0

    def add(label, before, after, delta=None):
        nonlocal total
        total += 1
        if len(changes) < 100:
            changes.append((label, before, after, delta))

    if previous["title"] != current["title"]:
        add(tr("Title"), previous["title"], current["title"])
    if previous.get("chart") != current.get("chart"):
        add(tr("Chart settings"),json.dumps(previous.get("chart"),ensure_ascii=False),json.dumps(current.get("chart"),ensure_ascii=False))
    for key,label in (("sources",tr("Input file versions")),("method",tr("Aggregation method")),("model",tr("Model"))):
        old = (previous.get("basis") or {}).get(key)
        new = (current.get("basis") or {}).get(key)
        if old != new:
            def display(value):
                if isinstance(value,list):
                    return ", ".join(f'{v["path"]} ({v["sha256"][:12]})' for v in value)
                return value
            add(label,display(old),display(new))
    old_rows, new_rows = previous["rows"], current["rows"]
    same_columns = previous["columns"] == current["columns"]
    if not same_columns:
        add(tr("Columns"), " · ".join(previous["columns"]), " · ".join(current["columns"]))
    def keys(rows):
        return [(isinstance(row[0], bool), row[0]) for row in rows]
    old_keys,new_keys = keys(old_rows),keys(new_rows)
    keyed = same_columns and all(len(set(k))==len(k) for k in (old_keys,new_keys))
    old = dict(zip(old_keys,old_rows)) if keyed else dict(enumerate(old_rows))
    new = dict(zip(new_keys,new_rows)) if keyed else dict(enumerate(new_rows))
    for key in dict.fromkeys([*old,*new]):
        a,b=old.get(key),new.get(key)
        label=str((a or b)[0]) if keyed else tr("Row {number}").format(number=key+1)
        if a is None or b is None or not same_columns:
            if a != b or not same_columns:
                add(label,json.dumps(a,ensure_ascii=False) if a else None,json.dumps(b,ensure_ascii=False) if b else None)
            continue
        for column,x,y in zip(current["columns"],a,b):
            if x==y and isinstance(x,bool)==isinstance(y,bool): continue
            add(f"{label} · {column}",x,y,_numeric_delta(x,y))
    return dict(total=total,changes=changes,keyed=keyed)

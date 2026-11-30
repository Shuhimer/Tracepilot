"""Compare published table versions without guessing ambiguous row identities."""
from decimal import Decimal
import json
from .i18n import tr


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
        return [json.dumps(row[0],ensure_ascii=False) for row in rows]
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
            numeric=type(x) in (float,int) and type(y) in (float,int)
            delta=format(Decimal(str(y))-Decimal(str(x)),"+,f") if numeric else None
            add(f"{label} · {column}",x,y,delta)
    return dict(total=total,changes=changes,keyed=keyed)

"""TracePilot templates over report rows, following Prism's column roles."""
from math import isfinite
from .i18n import tr


LABELS = {'bar': 'Bar', 'line': 'Line', 'scatter': 'Scatter', 'histogram': 'Histogram', 'box': 'Box plot', 'pie': 'Pie', 'donut': 'Donut'}


def numeric(value):
    if type(value) not in (int, float):
        return False
    try:
        return isfinite(value)
    except OverflowError:
        return False


def chart_view(report):
    spec = report.get("chart")
    if spec is None:
        return None
    try:
        return build_chart(report, spec)
    except ValueError as exc:
        return {"error":str(exc)}


def build_chart(report, spec):
    if not isinstance(spec, dict) or not isinstance(spec.get("type"), str) or spec["type"] not in LABELS:
        raise ValueError(tr("Select a supported chart type."))
    kind = spec["type"]
    columns = report["columns"]
    def index(role):
        name = spec.get(role)
        if not isinstance(name,str) or columns.count(name)!=1:
            raise ValueError(tr("Specify a unique table column name for {role}.").format(role=role))
        return columns.index(name)

    iy = index("y")
    ix = None if kind=="histogram" or (kind=="box" and "x" not in spec) else index("x")
    xs, ys = [], []
    missing = 0
    for row in report["rows"]:
        x, y = (row[ix] if ix is not None else None), row[iy]
        if y is None or (ix is not None and x is None):
            missing += 1
            if kind=="line":
                xs.append(x)
                ys.append(None)
            continue
        if not numeric(y) or (kind=="scatter" and not numeric(x)):
            raise ValueError(tr("Measurements and scatter coordinates must be JSON numbers."))
        xs.append(x)
        ys.append(y)
    if not any(v is not None for v in ys):
        raise ValueError(tr("There are no valid measurements to display."))
    xname = columns[ix] if ix is not None else ""
    yname = columns[iy]
    axis = {}
    if kind in ("pie","donut"):
        if min(ys)<0 or max(ys)==0:
            raise ValueError(tr("A composition chart requires nonnegative values with a positive total."))
        trace = dict(type="pie",labels=xs,values=ys,hole=0.5 if kind=="donut" else 0,sort=False)
    elif kind=="histogram":
        trace = dict(type="histogram",x=ys)
        xname,yname=yname,tr("Frequency")
    elif kind=="box":
        trace = dict(type="box",y=ys,name=yname,boxpoints="outliers")
        if ix is not None:
            trace["x"]=xs
            axis["type"]="category"
    else:
        if kind=="bar" and len(set(xs))!=len(xs):
            raise ValueError(tr("A bar chart requires one row per category. Aggregate the data first."))
        trace = dict(type="bar" if kind=="bar" else "scatter",x=xs,y=ys)
        if kind!="bar":
            trace["mode"]="lines+markers" if kind=="line" else "markers"
        if kind=="bar":
            axis["type"]="category"
    if kind=="line" and len(xs)<=8:
        ticks=[v for v in xs if v is not None]
        axis.update(tickmode="array",tickvals=ticks,ticktext=[str(v) for v in ticks])
    return dict(trace=trace,xaxis=dict(axis,title=dict(text=xname)),yaxis=dict(title=dict(text=yname)),
                label=tr(LABELS[kind]),missing=missing)

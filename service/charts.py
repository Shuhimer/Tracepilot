"""TracePilot templates over report rows, following Prism's column roles."""
from math import isfinite


LABELS = {"bar":"막대", "line":"선", "scatter":"산점도", "histogram":"히스토그램",
          "box":"상자그림", "pie":"원형", "donut":"도넛"}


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
        raise ValueError("지원하는 차트 유형을 선택하세요.")
    kind = spec["type"]
    columns = report["columns"]
    def index(role):
        name = spec.get(role)
        if not isinstance(name,str) or columns.count(name)!=1:
            raise ValueError(f"{role}에 표의 고유한 열 이름을 지정하세요.")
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
            raise ValueError("측정값과 산점도 좌표에는 JSON 숫자가 필요합니다.")
        xs.append(x)
        ys.append(y)
    if not any(v is not None for v in ys):
        raise ValueError("표시할 유효한 측정값이 없습니다.")
    xname = columns[ix] if ix is not None else ""
    yname = columns[iy]
    axis = {}
    if kind in ("pie","donut"):
        if min(ys)<0 or max(ys)==0:
            raise ValueError("구성비에는 음수가 없는 값과 양수 합계가 필요합니다.")
        trace = dict(type="pie",labels=xs,values=ys,hole=0.5 if kind=="donut" else 0,sort=False)
    elif kind=="histogram":
        trace = dict(type="histogram",x=ys)
        xname,yname=yname,"빈도"
    elif kind=="box":
        trace = dict(type="box",y=ys,name=yname,boxpoints="outliers")
        if ix is not None:
            trace["x"]=xs
            axis["type"]="category"
    else:
        if kind=="bar" and len(set(xs))!=len(xs):
            raise ValueError("막대 차트에는 범주별 한 행이 필요합니다. 먼저 집계하세요.")
        trace = dict(type="bar" if kind=="bar" else "scatter",x=xs,y=ys)
        if kind!="bar":
            trace["mode"]="lines+markers" if kind=="line" else "markers"
        if kind=="bar":
            axis["type"]="category"
    if kind=="line" and len(xs)<=8:
        ticks=[v for v in xs if v is not None]
        axis.update(tickmode="array",tickvals=ticks,ticktext=[str(v) for v in ticks])
    return dict(trace=trace,xaxis=dict(axis,title=dict(text=xname)),yaxis=dict(title=dict(text=yname)),
                label=LABELS[kind],missing=missing)

from service.charts import chart_view


def chart(kind,x="분류",y="값",rows=None):
    spec={"type":kind,"y":y}
    if x is not None:
        spec["x"]=x
    return chart_view({"columns":["분류","값"],"rows":rows if rows is not None else [[1,8],[3,2]],"chart":spec})


assert chart("bar")["trace"]["type"]=="bar"
assert chart("line",rows=[[1,8],[3,None],[7,2]])["trace"]["y"]==[8,None,2]
assert chart("scatter")["trace"]["x"]==[1,3]
assert chart("histogram",None)["trace"]["x"]==[8,2]
assert chart("box",None)["trace"]["y"]==[8,2]
assert chart("box")["trace"]["x"]==[1,3]
assert chart("pie")["trace"]["hole"]==0
assert chart("donut")["trace"]["hole"]>0
assert chart_view({"columns":[],"rows":[]}) is None
for invalid in (chart("bar",rows=[[1,2],[1,3]]),chart("donut",rows=[[1,-2]]),
                chart("scatter",rows=[["abc",1]]),chart("line",y="없음"),chart("box",None,rows=[])):
    assert invalid["error"]

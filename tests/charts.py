from service.answer_preview import answer_report
from service.report_schema import valid_report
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


snippet = '{"title":"Samples","columns":["value"],"rows":[[NaN]]}'
assert answer_report("```json\n" + snippet + "\n```", "report", valid_report)["rows"] == [[None]]
assert not valid_report({"title":"Samples","columns":["value"],"rows":[[float("inf")]]})
assert not valid_report({"title":"Samples","columns":["value"],"rows":[], "chart":{"limit":float("nan")}})


sparse_table = """| Month | Empty | Sales | Returns |
| --- | --- | --- | --- |
| Jan | | 1,234.50 | |
| Feb | | | 3 |
| Mar | | 0 | |"""
sparse_report = answer_report(sparse_table, "line report", valid_report)
assert sparse_report["chart"] == {"type": "line", "x": "Month", "y": "Sales"}
assert chart_view(sparse_report)["trace"]["y"] == [1234.5, None, 0]

precise_table = """| Month | Precise | Sales |
| --- | --- | --- |
| Jan | 1.00000000000000001 | 5 |
| Feb | 2.5 | 6 |"""
precise_report = answer_report(precise_table, "chart", valid_report)
assert precise_report["rows"] == [["Jan", "1.00000000000000001", 5], ["Feb", "2.5", 6]]
assert precise_report["chart"] == {"type": "bar", "x": "Month", "y": "Sales"}

duplicate_measures = """| Category | Sales | Sales | Orders |
| --- | --- | --- | --- |
| A | 1 | 2 | 5 |
| B | 2 | 3 | 6 |"""
assert answer_report(duplicate_measures, "chart", valid_report)["chart"]["y"] == "Orders"

duplicate_axis = """| Category | Category | Sales |
| --- | --- | --- |
| A | X | 1 |
| B | Y | 2 |"""
duplicate_axis_report = answer_report(duplicate_axis, "chart", valid_report)
assert "chart" not in duplicate_axis_report
assert duplicate_axis_report["rows"] == [["A", "X", "1"], ["B", "Y", "2"]]

repeated_categories = """| Category | Sales | Orders |
| --- | --- | --- |
| A | 1 | 2 |
| A | 2 | |"""
repeated_bar = answer_report(repeated_categories, "chart", valid_report)
assert repeated_bar["chart"]["y"] == "Orders"
assert chart_view(repeated_bar)["trace"]["y"] == [2]
assert "chart" not in answer_report(repeated_categories.replace("| A | 2 | |", "| A | 2 | 3 |"), "chart", valid_report)
repeated_line = answer_report(repeated_categories, "line chart", valid_report)
assert chart_view(repeated_line)["trace"]["y"] == [1, 2]

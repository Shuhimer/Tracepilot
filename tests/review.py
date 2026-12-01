from service.review import compare_reports


def report(rows):
    return {"title":"매출","columns":["월","매출"],"rows":rows}


old=report([["1월",10],["3월",1650000]])
new=report([["3월",1520000],["1월",10],["4월",100]])
diff=compare_reports(old,new)
assert diff["keyed"] and diff["total"]==2
assert ("3월 · 매출",1650000,1520000,"-130,000") in diff["changes"]
assert not compare_reports(report([["1월",1],["1월",2]]),new)["keyed"]
assert compare_reports(None,new) is None
assert compare_reports(new,new)["total"]==0

diff=compare_reports(report([[101,10]]),report([[101.0,12]]))
assert diff["keyed"] and diff["changes"]==[("101 · 매출",10,12,"+2")]
assert not compare_reports(report([[101,1],[101.0,2]]),new)["keyed"]
assert compare_reports(report([[True,1],[1,2]]),new)["keyed"]
assert compare_reports(report([]),report([]))["total"]==0

large=10**29
diff=compare_reports(report([["합계",1]]),report([["합계",large]]))
assert diff["changes"]==[("합계 · 매출",1,large,f"{large-1:+,}")]
diff=compare_reports(report([["합계",0.01]]),report([["합계",large]]))
assert diff["changes"]==[("합계 · 매출",0.01,large,f"{large-1:+,}.99")]

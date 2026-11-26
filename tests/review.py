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

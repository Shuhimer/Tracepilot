def valid_report(report):
    return (isinstance(report,dict) and isinstance(report.get("title"),str)
            and isinstance(report.get("columns"),list) and 0 < len(report["columns"]) <= 50
            and all(isinstance(x,str) for x in report["columns"])
            and isinstance(report.get("rows"),list) and len(report["rows"]) <= 5000
            and all(isinstance(r,list) and len(r)==len(report["columns"])
                    and all(isinstance(x,(str,int,float,bool)) or x is None for x in r) for r in report["rows"]))

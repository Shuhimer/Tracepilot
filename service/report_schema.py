import json


def parse_report_json(source):
    def constant(token):
        # Python data tools commonly serialize a missing observation as bare NaN.
        if token == "NaN":
            return None
        raise ValueError("Infinite values cannot be represented in a report.")

    return json.loads(source, parse_constant=constant)


def valid_report(report):
    shaped = (isinstance(report,dict) and isinstance(report.get("title"),str)
            and isinstance(report.get("columns"),list) and 0 < len(report["columns"]) <= 50
            and all(isinstance(x,str) for x in report["columns"])
            and isinstance(report.get("rows"),list) and len(report["rows"]) <= 5000
            and all(isinstance(r,list) and len(r)==len(report["columns"])
                    and all(isinstance(x,(str,int,float,bool)) or x is None for x in r) for r in report["rows"]))
    if not shaped:
        return False
    # Also catch overflow literals (1e400) and non-finite values in chart metadata
    # before the web service writes the report to PostgreSQL JSONB.
    try:
        json.dumps(report, allow_nan=False)
    except (ValueError, TypeError, RecursionError):
        return False
    return True

"""Advisory pricing uses known tokens once and never changes admission."""
import csv
from decimal import Decimal
import io
import os
from uuid import uuid4

from smoke import app, db


def main():
    client = app.test_client()
    url = "/admin/usage"
    admin = ("operator", "pw")

    def save(revision, action, subject, **kwargs):
        return client.post(url, auth=admin, headers={"Origin": os.environ["PUBLIC_ORIGIN"]},
                           data=dict(revision=revision, action=action, subject=subject, **kwargs)).status_code

    def export():
        page = client.get(url+"?format=csv&group=user", auth=admin)
        return list(csv.DictReader(io.StringIO(page.text)))[0]

    with db() as c:
        sid = uuid4()
        c.execute("""INSERT INTO usage_totals(day,owner_id,storage_id,model_id,calls,prompt_tokens,
            cached_tokens,output_tokens,missing_usage) VALUES
            ((now() AT TIME ZONE 'UTC')::date,'alice',%s,'local/1',3,1000000,200000,500000,2),
            ((now() AT TIME ZONE 'UTC')::date,'alice',%s,'unknown',1,100,10,0,0),
            (date_trunc('month',now() AT TIME ZONE 'UTC')::date-1,'alice',%s,'local/1',1,1000000,0,1000000,0)""",
            (sid,sid,sid))
    assert export()["token_cost_usd"] == "" and export()["unpriced_calls"] == "4"
    price = dict(input_rate="2",cached_rate="0.25",output_rate="6",allowance="0.1")
    for invalid in ("-1", "NaN", "1.2345678", "99999999999", "1e999"):
        assert save(0,"price_save","local/1",**{**price,"input_rate":invalid}) == 400
    assert save(0,"price_save","local/1",**price) == 303
    assert save(0,"price_remove","local/1") == 409
    row = export()
    assert Decimal(row["token_cost_usd"]) == Decimal("4.65") and Decimal(row["allowance_usd"]) == Decimal("0.2")
    assert row["unpriced_calls"] == "1" and row["prompt_tokens"] == "1000100"
    assert save(1,"budget_save","alice",monthly_usd="0") == 400
    assert save(1,"budget_save","alice",monthly_usd="5") == 303
    assert "Budget reached" not in client.get(url,auth=admin).text
    assert save(2,"budget_save","alice",monthly_usd="4.85") == 303
    page = client.get(url,auth=admin)
    assert "Budget reached" in page.text and "Partial usage" in page.text
    with db() as c:
        assert c.execute("SELECT usage_block_reason('alice',%s) AS reason",(sid,)).fetchone()["reason"] is None
    assert save(3,"budget_remove","alice") == 303
    assert save(4,"price_remove","local/1") == 303
    assert export()["token_cost_usd"] == ""
    print("Rate precision, partial usage, CSV, UTC budget warnings and unchanged admission passed.")


if __name__ == "__main__":
    main()

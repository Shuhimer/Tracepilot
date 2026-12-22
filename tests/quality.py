"""Answer grading, ratings, shared candidates and the comparison of two settings."""
import csv
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from psycopg.types.json import Jsonb
from smoke import app, db
from service.quality import grade


def grading():
    good = [("4300000", "Total: **₩4,300,000**"), ("4300000", "합계는 430만 원입니다"), ("123450000", "약 1억 2,345만 원"),
            ("4300000", "KRW 4.3 million"), ("37.5", "up 37.5%"), ("37.5", "37.54 percent"), ("-5", "fell by 5%"),
            ("100 ±1%", "about 100.9"), ("Seoul\n12", "In  SEOUL there are 12 stores"), ("0.5 ±0.1", "0.58")]
    bad = [("4300000", "430000"), ("37.5", "37.6"), ("100 ±1%", "101.2"), ("Seoul", "Busan"), ("12", "1200, v12"), ("5", ""), ("3", "3.5")]
    for expected, answer in good:
        assert grade(expected, answer) == [], (expected, answer)
    for expected, answer in bad:
        assert grade(expected, answer), (expected, answer)


def built_in():
    """Calculate every built-in answer again from its files."""
    samples = json.loads((Path(__file__).parents[1] / "service/quality_samples.json").read_text())
    tables = [{name: list(csv.DictReader(StringIO(text))) for name, text in item["files"].items()} for item in samples]
    months = {}
    for row in tables[0]["sales.csv"]:
        months[row["month"]] = months.get(row["month"], 0) + int(row["revenue_krw"])
    orders = {row["order_id"]: int(row["amount"]) for row in tables[2]["orders.csv"] if row["amount"]}
    regions, places = {}, {row["store_id"]: row["region"] for row in tables[3]["stores.csv"]}
    for row in tables[3]["sales.csv"]:
        regions[places[row["store_id"]]] = regions.get(places[row["store_id"]], 0) + int(row["revenue"])
    best = max(regions, key=regions.get)
    units = [(int(row["unit_price"]), int(row["quantity"])) for row in tables[4]["units.csv"]]
    answers = [sum(months.values()), f"{(months['2026-03'] / months['2026-01'] - 1) * 100:.1f}", f"{len(orders)}\n{sum(orders.values())}",
               f"{best}\n{regions[best]}", f"{sum(a * b for a, b in units) / sum(b for _, b in units):.2f}"]
    assert [item["expected"] for item in samples] == [str(value) for value in answers], answers
    assert all(set(item["name"]) == set(item["prompt"]) == {"en", "ko", "ja"} for item in samples)


def main():
    grading()
    built_in()
    client = app.test_client()
    with TemporaryDirectory() as blobs:
        os.environ["BLOB_ROOT"] = blobs

        def post(path, user="operator", **data):
            return client.post(path, auth=(user, "pw"), headers={"Origin": "https://test"}, data=data)

        def get(path, user="operator"):
            return client.get(path, auth=(user, "pw"))

        with db() as c:
            space = c.execute("INSERT INTO personal_storage(owner_id) VALUES ('alice') RETURNING id").fetchone()["id"]
            chat = c.execute("INSERT INTO analysis_session(owner_id,storage_id) VALUES ('alice',%s) RETURNING id", (space,)).fetchone()["id"]
            run = c.execute("SELECT submit_analysis('alice',%s,gen_random_uuid(),'secret question') AS id", (chat,)).fetchone()["id"]
        rate = f"/runs/{run}/rating"
        assert post(rate, "alice", rating="helpful").status_code == 404
        with db() as c:
            c.execute("UPDATE analysis_run SET status='running' WHERE id=%s", (run,))
            c.execute("UPDATE analysis_run SET status='succeeded',answer='wrong total' WHERE id=%s", (run,))
        assert post(rate, "bob", rating="helpful").status_code == 404 and post(rate, rating="helpful").status_code == 404
        assert post(rate, "alice", rating="wrong", reason="number", note="It is 5").status_code == 303
        assert "Reported as a problem" in get(f"/sessions/{chat}", "alice").text
        page = "/admin/quality"
        assert get(page, "alice").status_code == 403 and post(page, "alice", action="defaults").status_code == 403
        # Administrators see the count, but not a question that was not shared.
        assert "secret question" not in get(page).text and "0%" in get(page).text
        assert post(rate, "alice", rating="wrong", reason="number", note="It is 5", shared="1").status_code == 303
        assert "secret question" in get(page).text and "secret question</textarea>" in get(f"{page}?from={run}").text
        sample = dict(action="save", name="From a user", prompt="Total of data.csv?", expected=" 5 \n\n", source=str(run))
        assert post(page, **sample, files=(BytesIO(b"a\n2\n3\n"), "data.csv")).status_code == 303
        assert "secret question" not in get(page).text and post(page, **sample).status_code == 409
        for _ in range(2):
            assert post(page, action="defaults").status_code == 303
        with db() as c:
            samples = {row["name"]: str(row["id"]) for row in c.execute("SELECT id,name FROM quality_sample")}
            assert len(samples) == 6
            release = c.execute("""INSERT INTO skill_release(author,name,description,body,state,version)
                VALUES ('bob','totals','Totals','Sum it','approved',1) RETURNING id""").fetchone()["id"]
            c.execute("INSERT INTO model_price(model_id,input_rate,cached_rate,output_rate) VALUES ('m',2,1,10)")
        chosen = [samples["From a user"], samples["Quarter total"]]
        assert post(page, action="evaluate", name="Same", sample=chosen).status_code == 400
        made = post(page, action="evaluate", name="Instructions", sample=chosen, b_instructions="Always compute.", b_skill=str(release))
        assert made.status_code == 303, made.text
        with db() as c:
            runs = c.execute("""SELECT q.position,q.side,r.id,r.prompt,r.storage_id,r.execution_mode,r.tool_settings->'skill_snapshot' AS skills
                FROM quality_result q JOIN analysis_run r ON r.id=q.run_id ORDER BY 1,2""").fetchall()
            assert len(runs) == 4 and {row["execution_mode"] for row in runs} == {"review"}
            assert runs[0]["storage_id"] != runs[1]["storage_id"] and runs[0]["prompt"].endswith("@sample-1")
            assert not runs[0]["skills"] and [skill["name"] for skill in runs[1]["skills"]] == ["totals"], runs[1]
            assert c.execute("SELECT storage_id FROM project_preference").fetchone()["storage_id"] == runs[1]["storage_id"]
            assert c.execute("SELECT count(*) AS n FROM workspace_file WHERE storage_id=%s", (runs[0]["storage_id"],)).fetchone()["n"] == 2
        assert "4 runs remaining" in get(made.location).text

        def finish(row, status, answer):
            with db() as c:
                c.execute("UPDATE analysis_run SET status='running' WHERE id=%s", (row["id"],))
                c.execute("INSERT INTO model_call_usage(run_id,call_number,model_connection,model_id,prompt_tokens,cached_tokens,output_tokens) VALUES (%s,1,'default','m',1000,500,100)", (row["id"],))
                c.execute("UPDATE analysis_run SET status=%s,answer=%s WHERE id=%s", (status, answer, row["id"]))
        for row, status, answer in zip(runs, ("succeeded", "succeeded", "failed", "succeeded"), ("It is 6", "It is 5", None, "₩4,300,000")):
            finish(row, status, answer)
        result = get(made.location).text
        assert "0 / 2" in result and "2 / 2" in result and "Not found: 5" in result and "$0.0050" in result, result
        # Results outlive the chats that produced them.
        with db() as c:
            c.execute("DELETE FROM analysis_session")
        assert get(made.location).text.count("2 / 2") == 1

        # A skill trial can use the same samples.
        with db() as c:
            c.execute("INSERT INTO personal_skill(owner_id,name,description,body,enabled) VALUES ('alice','sum','Sum','Add numbers',true)")
        assert "Quarter total" in get("/settings/skills", "alice").text
        trial = post("/settings/skills/sum/trial", "alice", prompt="", sample=samples["Quarter total"])
        assert trial.status_code == 303, trial.text
        with db() as c:
            pair = c.execute("SELECT r.* FROM analysis_run r JOIN analysis_session a ON a.id=r.session_id WHERE a.owner_id='alice' ORDER BY r.created_at,a.title DESC").fetchall()
        for row, answer in zip(pair, ("1", "4300000")):
            finish(row, "succeeded", answer)
        shown = get(trial.location, "alice").text
        assert "Matches the expected answer" in shown and "Does not match" in shown
    print("Answer grading, private ratings, samples, setting comparison and skill samples passed.")


if __name__ == "__main__":
    main()

"""Answer grading, ratings, shared candidates and the comparison of two settings."""
from io import BytesIO
from itertools import product
import os
import re
from tempfile import TemporaryDirectory
from time import perf_counter

from psycopg.types.json import Jsonb
from smoke import app, db
from service.quality import chance, compare, grade


def grading():
    good = [("4300000", "Total: **₩4,300,000**"), ("4300000", "합계는 430만 원입니다"), ("123450000", "약 1억 2,345만 원"),
            ("4300000", "KRW 4.3 million"), ("37.5", "up 37.5%"), ("37.5", "37.54 percent"), ("-5", "fell by 5%"),
            ("100 ±1%", "about 100.9"), ("Seoul\n12", "In  SEOUL there are 12 stores"), ("0.5 ±0.1", "0.58")]
    bad = [("4300000", "430000"), ("37.5", "37.6"), ("100 ±1%", "101.2"), ("Seoul", "Busan"), ("12", "1200, v12"), ("5", ""), ("3", "3.5")]
    for expected, answer in good:
        assert grade(expected, answer) == [], (expected, answer)
    for expected, answer in bad:
        assert grade(expected, answer), (expected, answer)


def statistics():
    """The exact test, compared with counting every combination of signs."""
    for values in ([1] * 5, [1] * 6, [1, 1, 1, -1, 0], [.4, -.2, .6, .2], [1 / 3, 2 / 3, -1 / 3], [0, 0], [.5] * 3 + [-1]):
        steps = [round(value * 120) for value in values]
        sums = [abs(sum(sign * step for sign, step in zip(signs, steps))) for signs in product((1, -1), repeat=len(steps))]
        assert abs(chance(values) - sum(value >= abs(sum(steps)) for value in sums) / len(sums)) < 1e-9, values
    assert chance([1] * 5) > .05 > chance([1] * 6)
    pair = lambda a, b, done=5: {"done": [done, done], "correct": [a, b]}
    # Repeating one sample does not turn it into many samples.
    assert compare([pair(0, 5)])["chance"] == 1
    result = compare([pair(0, 5), pair(5, 5), pair(3, 2), {"done": [0, 5], "correct": [0, 5]}])
    assert (result["samples"], result["a"], result["b"], round(result["points"], 1)) == (3, 1, 1, 26.7)
    assert compare([]) is None
    started = perf_counter()
    chance([(index % 21 - 9) / 10 for index in range(100)])
    assert perf_counter() - started < 5


def main():
    grading()
    statistics()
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
        form = get(f"{page}?from={run}").text
        assert "secret question" in get(page).text and "secret question</textarea>" in form
        version = re.search(r'name="report_version" value="([^"]+)"', form).group(1)
        sample = dict(action="save", name="From a user", prompt="Total of data.csv?", expected=" 5 \n\n", source=str(run), report_version=version)
        assert post(page, **sample, files=(BytesIO(b"a\n2\n3\n"), "data.csv")).status_code == 303
        assert "secret question" not in get(page).text and post(page, **sample).status_code == 409
        # Adding them again, in another language or over those of an earlier version, creates no duplicates.
        for language in ("en", "en", "ko"):
            with db() as c:
                if language == "ko":
                    c.execute("UPDATE quality_sample SET builtin=NULL WHERE name='Growth rate'")
            assert client.post(page, auth=("operator", "pw"), data={"action": "defaults"}, headers={
                "Origin": "https://test", "Accept-Language": language}).status_code == 303
        with db() as c:
            samples = {row["name"]: str(row["id"]) for row in c.execute("SELECT id,name FROM quality_sample")}
            assert len(samples) == 31 and c.execute("SELECT name FROM quality_sample WHERE reported").fetchone()["name"] == "From a user"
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
        # The same comparison again adds to the result. Unequal counts and stopped runs are allowed.
        assert "No clear difference" in result and "Reported by people" in result
        assert post(made.location, "alice", action="repeat").status_code == 403
        assert post(made.location, action="repeat", rounds="9").status_code == 400
        assert post(made.location, action="repeat", rounds="2").status_code == 303
        assert post(made.location, action="repeat", rounds="1").status_code == 409
        with db() as c:
            more = c.execute("""SELECT q.position,q.side,q.round,r.id,r.prompt,r.storage_id,r.tool_settings->'skill_snapshot' AS skills
                FROM quality_result q JOIN analysis_run r ON r.id=q.run_id WHERE q.round>1 ORDER BY r.storage_id,r.created_at,q.round,q.position""").fetchall()
            assert len(more) == 8 and {row["round"] for row in more} == {2, 3} and len({row["storage_id"] for row in more}) == 2
            assert not {row["storage_id"] for row in more} & {row["storage_id"] for row in runs}
            assert all(bool(row["skills"]) == (row["side"] == 1) and row["prompt"].endswith(f"@sample-{row['position']+1}") for row in more)
        for row in more:
            if row["round"] == 2:
                finish(row, "succeeded", "5 and 4,300,000" if row["side"] else "none")
        with db() as c:
            c.execute("UPDATE analysis_run SET status='running' WHERE id=%s", (next(row["id"] for row in more if row["round"] == 3),))
        assert "4 runs remaining" in get(made.location).text
        assert post(made.location, "alice", action="stop").status_code == 403
        assert post(made.location, action="stop").status_code == 303
        with db() as c:
            states = c.execute("SELECT r.status,r.cancel_requested FROM quality_result q JOIN analysis_run r ON r.id=q.run_id WHERE q.round=3").fetchall()
            assert sorted(row["status"] for row in states) == ["canceled"] * 3 + ["running"] and all(row["cancel_requested"] for row in states)
            c.execute("UPDATE analysis_run SET status='canceled' WHERE status='running'")
        result = get(made.location).text
        assert "0 / 4" in result and "4 / 4" in result and "+100.0" in result and "50.0%" in result and "No clear difference" in result, result
        # Limits: rounds of one comparison, and runs started at once.
        assert post(made.location, action="repeat", rounds="5").status_code == 303 and post(made.location, action="stop").status_code == 303
        assert post(made.location, action="repeat", rounds="3").status_code == 400
        everything = list(samples.values())
        assert post(page, action="evaluate", name="Large", sample=everything, rounds="5", b_effort="high").status_code == 400
        large = post(page, action="evaluate", name="Large", sample=everything, rounds="1", b_effort="high")
        assert large.status_code == 303 and "62 runs remaining" in get(large.location).text and post(large.location, action="stop").status_code == 303
        # A comparison from before migration 070 can be read, but not repeated.
        with db() as c:
            c.execute("UPDATE quality_result SET prompt=NULL,bundle=NULL WHERE evaluation_id::text=%s", (large.location.rsplit("/", 1)[-1],))
        assert "Repeat comparison" not in get(large.location).text and post(large.location, action="repeat").status_code == 409
        with db() as c:
            c.execute("UPDATE skill_release SET state='closed'")
        assert post(made.location, action="repeat").status_code == 409

        # Results outlive the chats that produced them.
        with db() as c:
            c.execute("DELETE FROM analysis_session")
        assert get(made.location).text.count("4 / 4") == 1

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

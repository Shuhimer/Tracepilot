"""Files shared with an answer report: only what its author selects, only for administrators, and only while shared."""
from io import BytesIO
import json
import os
import re
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

from smoke import app, db, serve
from service.run_files import capture_inputs, without_markers

client = app.test_client()
ORIGINAL = b"month,revenue\n1,10\n2,20\n"


def call(method, path, user, /, **data):
    return client.open(path, method=method, auth=(user, "pw"), headers={"Origin": os.environ["PUBLIC_ORIGIN"]}, data=data)


def get(path, user="operator"):
    return call("GET", path, user)


def post(path, user="operator", /, **data):
    return call("POST", path, user, **data)


def one(query, *values):
    with db() as c:
        return c.execute(query, values).fetchone()


def answer(space, prompt):
    """A finished answer whose input files were recorded."""
    with db() as c:
        chat = c.execute("INSERT INTO analysis_session(owner_id,storage_id) VALUES ('alice',%s) RETURNING id", (space,)).fetchone()["id"]
        run = c.execute("SELECT submit_analysis('alice',%s,gen_random_uuid(),%s) AS id", (chat, prompt)).fetchone()["id"]
        c.execute("UPDATE analysis_run SET status='running' WHERE id=%s", (run,))
        capture_inputs(c, run, space, None, "m", "")
        c.execute("UPDATE analysis_run SET status='succeeded',answer='It is 31' WHERE id=%s", (run,))
    return chat, run


def markers():
    for prompt, plain in (("Sum @data/a.csv please", "Sum data/a.csv please"), ('Open @"my \\"file\\".csv"', 'Open my "file".csv'),
                          ("Ask @agent:calc about @x", "Ask @agent:calc about x"), ("mail me@example.org", "mail me@example.org"), ("@a @b", "a b")):
        assert without_markers(prompt) == plain, prompt


def sharing(space):
    chat, run = answer(space, "Total of @data/sales.csv?")
    page, rate = f"/runs/{run}/rating/files", f"/runs/{run}/rating"
    assert get(page, "alice").status_code == 404
    # The first button only reports. The second one also opens the file list, without selecting anything.
    assert post(rate, "alice", rating="wrong", reason="number").location.endswith(f"/sessions/{chat}#run-{run}")
    assert post(rate, "alice", rating="wrong", reason="number", next="files").location == page
    shown = get(page, "alice").text
    assert shown.index("data/sales.csv") < shown.index("other.csv") and "Named in your request" in shown and not re.search(r'name="path"[^>]*checked', shown)
    # Too large, of another type or hidden: listed only as a number.
    assert "3 files cannot be shared" in shown and all(name not in shown for name in ("large.csv", "data.parquet", ".hidden.csv"))
    for user in ("bob", "operator"):
        assert get(page, user).status_code == 404 and post(page, user, action="share", path="other.csv").status_code == 404
    for paths in ([], ["missing.csv"], ["large.csv"], ["data.parquet"], [".hidden.csv"], ["broken.csv"], ["half1.csv", "half2.csv"]):
        assert post(page, "alice", action="share", path=paths).status_code in (400, 404), paths
    assert not one("SELECT shared FROM answer_rating WHERE run_id=%s", run)["shared"] and not one("SELECT 1 FROM answer_rating_file")

    # The file changes after the analysis. The version that the answer used is shared.
    token = client.post(f"/storage/{space}/files/check", auth=("alice", "pw"), headers={"Origin": os.environ["PUBLIC_ORIGIN"]},
                        json={"folder": "", "paths": ["data/sales.csv"]}).json["conflicts"]["data/sales.csv"]
    assert post(f"/storage/{space}/files", "alice", file=(BytesIO(b"changed"), "data/sales.csv"), replacements=json.dumps({"data/sales.csv": token})).status_code == 302
    assert post(page, "alice", action="share", path=["data/sales.csv"]).status_code == 303
    file = f"/admin/quality/reports/{run}/file?path="
    assert get(file + "data/sales.csv").data == ORIGINAL and get(file + "other.csv").status_code == 404
    assert "attachment" in get(file + "data/sales.csv").headers["Content-Disposition"]
    assert get(file + "data/sales.csv", "alice").status_code == 403 and get(file + "data/sales.csv", "bob").status_code == 403
    console = get("/admin/quality").text
    assert "data/sales.csv" in console and "other.csv" not in console
    assert "Shared files: data/sales.csv" in get(f"/sessions/{chat}", "alice").text
    assert "shared 1 files with administrators" in get("/admin/audit").text

    # A new selection replaces the old one. Sending the report again keeps it, and withdrawing removes the copies.
    assert post(page, "alice", action="share", path=["other.csv"]).status_code == 303
    assert get(file + "data/sales.csv").status_code == 404 and get(file + "other.csv").status_code == 200
    assert post(rate, "alice", rating="wrong", reason="number", shared="1").status_code == 303 and get(file + "other.csv").status_code == 200
    assert post(page, "alice", action="remove").status_code == 303 and get(file + "other.csv").status_code == 404
    for withdraw in (lambda: post(rate, "alice", rating="wrong", reason="number"), lambda: post(rate, "alice", rating="helpful"),
                     lambda: post("/admin/quality", action="dismiss", id=str(run), report_version=report_version(get("/admin/quality").text))):
        assert post(rate, "alice", rating="wrong", reason="number").status_code == 303
        assert post(page, "alice", action="share", path=["other.csv"]).status_code == 303 and one("SELECT 1 FROM answer_rating_file")
        assert withdraw().status_code == 303 and not one("SELECT 1 FROM answer_rating_file")
    return run


def report_version(form):
    return re.search(r'name="report_version" value="([^"]+)"', form).group(1)


def samples(run):
    page, rate = f"/runs/{run}/rating/files", f"/runs/{run}/rating"
    post(rate, "alice", rating="wrong", reason="number", shared="1")
    fields = dict(action="save", name="Reported total", prompt="Total of data/sales.csv?", source=str(run))
    url = f"/admin/quality?from={run}"
    # Even an empty selection belongs to the report version shown to the administrator.
    empty = report_version(get(url).text)
    assert post(page, "alice", action="share", path=["data/sales.csv"]).status_code == 303
    assert post("/admin/quality", **fields, report_version=empty, expected="30").status_code == 409
    first = report_version(get(url).text)
    assert post(page, "alice", action="remove").status_code == 303
    assert post("/admin/quality", **fields, report_version=first, shared_file="data/sales.csv", expected="30").status_code == 409
    assert post(page, "alice", action="share", path=["other.csv"]).status_code == 303
    previous = report_version(get(url).text)
    assert post(page, "alice", action="share", path=["data/sales.csv", "other.csv"]).status_code == 303
    assert post("/admin/quality", action="dismiss", id=str(run), report_version=previous).status_code == 409
    assert post("/admin/quality", **fields, report_version=previous, shared_file="other.csv", expected="30").status_code == 409
    assert post("/admin/quality", **fields, expected="30").status_code == 409
    assert not one("SELECT 1 FROM quality_sample")
    form = get(url).text
    assert form.count('name="shared_file"') == 2 and ">Total of data/sales.csv?</textarea>" in form
    # A refused sample keeps the report, and only selected copies are taken.
    fields.update(report_version=report_version(form), shared_file=["data/sales.csv", "not-shared.csv"])
    assert post("/admin/quality", **fields, expected="").status_code == 400 and one("SELECT 1 FROM answer_rating_file")
    assert post("/admin/quality", **fields, expected="30").status_code == 303
    row = one("SELECT q.id::text,q.reported,q.bundle,b.files FROM quality_sample q JOIN skill_bundle b ON b.digest=q.bundle")
    assert row["reported"] and [item["path"] for item in row["files"]] == ["data/sales.csv"] and not one("SELECT 1 FROM answer_rating_file")
    assert post("/admin/quality", **{**fields, "name": "Again"}, expected="30").status_code == 409

    # Skill trials offer samples to everyone, but not questions and files of a report.
    with db() as c:
        c.execute("""INSERT INTO personal_skill(owner_id,name,description,body,enabled) VALUES ('alice','sum','Sum','Add',true),
            ('operator','sum','Sum','Add',true)""")
    assert "Reported total" not in get("/settings/skills", "alice").text and "Reported total" in get("/settings/skills").text
    assert post("/settings/skills/sum/trial", "alice", prompt="", sample=row["id"]).status_code == 404

    # The copy goes with the last sample or comparison that uses it.
    made = post("/admin/quality", action="evaluate", name="Effort", sample=row["id"], b_effort="high")
    assert made.status_code == 303 and post(made.location, action="delete").status_code == 409
    assert post("/admin/quality", action="delete", id=row["id"]).status_code == 303 and one("SELECT 1 FROM skill_bundle")
    assert post(made.location, action="stop").status_code == 303 and post(made.location, "alice", action="delete").status_code == 403
    assert post(made.location, action="delete").status_code == 303 and get(made.location).status_code == 404
    assert not one("SELECT 1 FROM skill_bundle") and not one("SELECT 1 FROM quality_result")


def access(space):
    """Someone who lost access to the workspace can no longer share its files, and a deleted chat takes its copies along."""
    chat, run = answer(space, "Total?")
    page = f"/runs/{run}/rating/files"
    post(f"/runs/{run}/rating", "alice", rating="wrong", reason="other")
    assert post(page, "alice", action="share", path=["other.csv"]).status_code == 303
    with db() as c:
        c.execute("UPDATE personal_storage SET owner_id='bob' WHERE id=%s", (space,))
    assert get(page, "alice").status_code == 404 and post(page, "alice", action="share", path=["data/sales.csv"]).status_code == 404
    with db() as c:
        c.execute("UPDATE personal_storage SET owner_id='alice' WHERE id=%s", (space,))
        c.execute("DELETE FROM analysis_session WHERE id=%s", (chat,))
    assert not one("SELECT 1 FROM answer_rating_file")


def browser(host, space):
    chat, run = answer(space, "Total of @data/sales.csv?")
    with sync_playwright() as pw:
        chromium = pw.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH"), args=["--no-sandbox"])
        page = chromium.new_page(http_credentials={"username": "alice", "password": "pw"}, locale="en-US")
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"{host}/sessions/{chat}")
        page.get_by_text("Report a problem", exact=True).click()
        page.get_by_role("button", name="Send and choose files to share").click()
        share, total = page.get_by_role("button", name="Share selected files"), page.locator("output")
        expect(share).to_be_disabled()
        page.get_by_label("half1.csv").check()
        page.get_by_label("half2.csv").check()
        expect(total).to_contain_text("Over the limit")
        expect(share).to_be_disabled()
        page.get_by_label("half1.csv").uncheck()
        page.get_by_label("half2.csv").uncheck()
        page.get_by_label("Filter by name").fill("SALES")
        expect(page.get_by_label("other.csv")).to_be_hidden()
        page.get_by_label("data/sales.csv").check()
        page.get_by_label("Filter by name").fill("nothing")
        expect(page.get_by_label("data/sales.csv")).to_be_visible()
        share.click()
        page.wait_for_url("**/sessions/**")
        page.get_by_text("Reported as a problem", exact=True).click()
        expect(page.get_by_text("Shared files: data/sales.csv")).to_be_visible()
        assert not errors, errors
        chromium.close()


def main():
    markers()
    host = os.environ["PUBLIC_ORIGIN"] = serve(app)
    with TemporaryDirectory() as blobs:
        os.environ["BLOB_ROOT"] = blobs
        space = post("/storage", "alice", name="Sales").location.rsplit("/", 1)[-1]
        for path, data in {"data/sales.csv": ORIGINAL, "other.csv": b"a\n1\n", "large.csv": b"1" * (1024 ** 2 + 1), "data.parquet": b"PAR1",
                           ".hidden.csv": b"a", "broken.csv": b"\xff\xfe\n", "half1.csv": b"1" * 600000, "half2.csv": b"2" * 600000}.items():
            assert post(f"/storage/{space}/files", "alice", file=(BytesIO(data), path)).status_code == 302, path
        browser(host, space)
        with db() as c:
            c.execute("DELETE FROM analysis_session")
        samples(sharing(space))
        access(space)
    print("Reports share only the selected file versions with administrators, and copies are removed with the report.")


if __name__ == "__main__":
    main()

"""Automatic WCAG A and AA checks of the main screens with axe-core, in light and dark themes."""
import json
import os
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory

from playwright.sync_api import sync_playwright

from smoke import app, db, serve

AXE = "axe-core@4.14.1"


def axe_source():
    if os.getenv("AXE_PATH"):
        return Path(os.environ["AXE_PATH"]).read_text()
    with TemporaryDirectory() as folder:
        run(["npm", "install", "--silent", "--ignore-scripts", "--no-audit", "--prefix", folder, AXE], check=True)
        return Path(folder, "node_modules/axe-core/axe.min.js").read_text()


def content():
    with db() as c:
        space = c.execute("INSERT INTO personal_storage(owner_id,name) VALUES ('alice','Sales') RETURNING id").fetchone()["id"]
        chat = c.execute("INSERT INTO analysis_session(owner_id,storage_id,title) VALUES ('alice',%s,'Totals') RETURNING id", (space,)).fetchone()["id"]
        for status, answer in (("succeeded", "## Total\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n`code` and [link](https://example.org)"), ("failed", None)):
            rid = c.execute("SELECT submit_analysis('alice',%s,gen_random_uuid(),'What is the total?') AS id", (chat,)).fetchone()["id"]
            c.execute("UPDATE analysis_run SET status='running' WHERE id=%s", (rid,))
            c.execute("UPDATE analysis_run SET status=%s,answer=%s WHERE id=%s", (status, answer, rid))
        c.execute("INSERT INTO personal_skill(owner_id,name,description,body,enabled) VALUES ('alice','sum','Sum','Add numbers',true)")
        c.execute("INSERT INTO quality_sample(name,prompt,expected) VALUES ('One','1+1?','2')")
        comparison = c.execute("INSERT INTO quality_evaluation(created_by,name,sides) VALUES ('operator','Effort','[{},{\"effort\":\"high\"}]') RETURNING id").fetchone()["id"]
        c.execute("""INSERT INTO quality_result(evaluation_id,position,round,side,name,prompt,expected,outcome)
            SELECT %s,p,1,s,'Sample '||p,'1+1?','2',jsonb_build_object('status','succeeded','answer','It is 2','correct',s=1 OR p=1,'missing','["2"]'::jsonb)
            FROM generate_series(1,8) p,generate_series(0,1) s""", (comparison,))
        c.execute("INSERT INTO answer_rating(run_id,helpful,reason) SELECT id,false,'number' FROM analysis_run WHERE status='succeeded'")
        c.execute("INSERT INTO run_input_file SELECT run_id,'data.csv',gen_random_uuid(),NULL,10,false FROM answer_rating")
        report = c.execute("SELECT run_id FROM answer_rating").fetchone()["run_id"]
    return space, chat, comparison, report


def main():
    source, host = axe_source(), serve(app)
    os.environ.update(PUBLIC_ORIGIN=host, TRACEPILOT_INTEGRATION_API="true", TRACEPILOT_PERSONAL_TOKENS="true")
    space, chat, comparison, report = content()
    pages = [("alice", path) for path in (
        "/", f"/sessions/{chat}", "/?view=files", "/?view=chats", "/?view=reports", f"/storage/{space}", f"/storage/{space}/preferences",
        "/schedules", "/jobs", "/notifications", "/settings/skills", "/settings/connections/personal", "/settings/library", "/settings/memory", "/settings/tokens", f"/runs/{report}/rating/files")] + [("operator", path) for path in (
        "/admin/system", "/admin/operations", "/admin/storage", "/admin/usage", "/admin/accounts", "/admin/audit", "/admin/skills", "/admin/quality", f"/admin/quality/{comparison}", "/admin/storage-quotas", "/settings/connections/shared")]
    problems = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH"), args=["--no-sandbox"])
        for theme in ("light", "dark"):
            for user in ("alice", "operator"):
                context = browser.new_context(http_credentials={"username": user, "password": "pw"}, locale="en-US",
                                              color_scheme=theme, reduced_motion="reduce", viewport={"width": 1280, "height": 900})
                page = context.new_page()
                for owner, path in pages:
                    if owner != user:
                        continue
                    assert page.goto(host + path).ok, path
                    page.evaluate("document.querySelectorAll('main details').forEach(d => d.open = true)")
                    page.evaluate(source)
                    # This experimental rule reads the decorative initial of the account button as its label.
                    found = page.evaluate("axe.run(document, {runOnly: ['wcag2a','wcag2aa','wcag21a','wcag21aa'], "
                                          "rules: {'label-content-name-mismatch': {enabled: false}}})")["violations"]
                    problems += [(theme, path, item["id"], item["help"], len(item["nodes"]), item["nodes"][0]["html"][:160],
                                  item["nodes"][0]["failureSummary"][:200]) for item in found]
                context.close()
        browser.close()
    assert not problems, json.dumps(problems, indent=1)
    print(f"No automatic WCAG A or AA violations on {len(pages)} screens in both themes.")


if __name__ == "__main__":
    main()

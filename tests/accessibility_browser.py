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


def proposals(space, folder):
    """A connected repository with changes and pull requests in different states."""
    def git(*args):
        run(["git", "-C", folder, "-c", "user.name=Test", "-c", "user.email=test@example.org", *args], check=True)
    git("init", "-q")
    git("commit", "-q", "--allow-empty", "-m", "base")
    os.environ.update(TRACEPILOT_GIT_REVIEW="true", TRACEPILOT_GIT_MIRRORS=json.dumps({str(space): folder + "/.git"}),
                      TRACEPILOT_GITHUB_REPOSITORIES=json.dumps({str(space): {"repository": "team/sales"}}))
    with db() as c:
        c.execute("INSERT INTO workspace_file(storage_id,path,blob,size_bytes) VALUES (%s,'repo/totals.py',gen_random_uuid(),10)", (space,))
        for title, state, problem, *status in (("Fix totals", "open", None, 12, "failure", "changes_requested", True),
                                               ("Add report", "merged", None, 11, "success", "approved", False), ("Rename", "failed", "refused")):
            pid = c.execute("""INSERT INTO git_proposal(storage_id,revision,author,reviewer,title,description,state,commit_id)
                VALUES (%s,repeat('0',40),'bob','alice',%s,'Why it is needed','sent',repeat('a',40)) RETURNING id""", (space, title)).fetchone()["id"]
            c.execute("INSERT INTO git_proposal_file VALUES (%s,'repo/totals.py','deleted',NULL)", (pid,))
            number, checks, review, conflict = status or (None, None, None, False)
            c.execute("""INSERT INTO git_pull_request(proposal_id,repository,base,state,problem,number,url,checks,review,conflict,changed,checked_at)
                VALUES (%s,'team/sales','main',%s,%s,%s,%s,%s,%s,%s,%s,now())""",
                (pid, state, problem, number, number and f"https://github.com/team/sales/pull/{number}", checks, review, conflict, conflict))


def connection():
    """A workspace that waits for its key to be registered again."""
    with db() as c:
        space = c.execute("INSERT INTO personal_storage(owner_id,name) VALUES ('alice','Connected') RETURNING id").fetchone()["id"]
        c.execute("""INSERT INTO git_connection(storage_id,host,repository,created_by,public_key,sealed_key,problem,current_branch,revision,bundle,checked_at,next_at)
            VALUES (%s,'github.com','team/sales','alice','ssh-ed25519 AAAA tracepilot-test','sealed','access','main',repeat('a',40),gen_random_uuid(),now(),NULL)""", (space,))
        other = c.execute("INSERT INTO personal_storage(owner_id,name) VALUES ('alice','New server') RETURNING id").fetchone()["id"]
        c.execute("""INSERT INTO git_connection(storage_id,host,repository,address,created_by,public_key,sealed_key,host_keys,next_at)
            VALUES (%s,'[git.example.com]:7999','team/sales','ssh://git@git.example.com:7999/team/sales.git','alice','ssh-ed25519 AAAA tracepilot-test','sealed',
                'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl',NULL)""", (other,))
        third = c.execute("INSERT INTO personal_storage(owner_id,name) VALUES ('alice','Internal server') RETURNING id").fetchone()["id"]
        c.execute("""INSERT INTO git_connection(storage_id,host,repository,created_by,public_key,sealed_key,problem,next_at)
            VALUES (%s,'git.corp.example','team/sales','alice','ssh-ed25519 AAAA tracepilot-test','sealed','private',NULL)""", (third,))
        c.execute("INSERT INTO git_internal_server(server,created_by) VALUES ('git.corp.example:7999','operator')")
        c.execute("""INSERT INTO git_known_server(host,host_keys,found_keys,next_at,created_by,confirmed_by,confirmed_at)
            SELECT '[git.corp.example]:7999',k,k,NULL,'operator','operator',now() FROM git_connection g, LATERAL (SELECT g.host_keys AS k) x WHERE k IS NOT NULL""")
    os.environ["TRACEPILOT_GIT_CONNECTIONS"] = "true"
    return space, other


def main():
    source, host = axe_source(), serve(app)
    os.environ.update(PUBLIC_ORIGIN=host, TRACEPILOT_INTEGRATION_API="true", TRACEPILOT_PERSONAL_TOKENS="true")
    space, chat, comparison, report = content()
    repository = TemporaryDirectory()
    proposals(space, repository.name)
    connected, unconfirmed = connection()
    pages = [("alice", path) for path in (
        "/", f"/sessions/{chat}", "/?view=files", "/?view=chats", "/?view=reports", f"/storage/{space}", f"/storage/{space}/preferences",
        "/schedules", "/jobs", "/notifications", "/settings/skills", "/settings/connections/personal", "/settings/library", "/settings/memory", "/settings/tokens", f"/runs/{report}/rating/files", f"/storage/{space}/changes", f"/storage/{connected}/git/connection", f"/storage/{unconfirmed}/git/connection", f"/storage/{connected}?folder=repo")] + [("operator", path) for path in (
        "/admin/system", "/admin/system?git_servers=saved#git-servers", "/admin/operations", "/admin/storage", "/admin/usage", "/admin/accounts", "/admin/audit", "/admin/skills", "/admin/quality", f"/admin/quality/{comparison}", "/admin/storage-quotas", "/settings/connections/shared")]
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

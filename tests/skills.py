"""Skill ownership, selections, and immutable run snapshots on a dedicated database."""
import base64
import os
import tempfile
from pathlib import Path
from psycopg.types.json import Jsonb
from uuid import uuid4

from smoke import app, db, token


def main():
    os.environ.setdefault("MODEL_URL", "http://localhost/unused")
    client = app.test_client()
    def auth(user):
        return {"Origin": "https://test", "Authorization": "Basic " + base64.b64encode((user + ":pw").encode()).decode()}
    alice, bob = auth("alice"), auth("bob")
    def save(headers, name, body, **extra):
        return client.post("/settings/skills", headers=headers, data={"action": "save", "name": name, "description": "Fixture skill", "body": body, **extra})
    def settings(path):
        with db() as c:
            return c.execute("SELECT tool_settings FROM analysis_session WHERE id=%s", (path.split('/')[-1],)).fetchone()["tool_settings"]
    def submit(path, headers):
        assert client.post(path, headers=headers, data={"key": str(uuid4()), "prompt": "analyze this"}).status_code == 302
        with db() as c:
            c.execute("UPDATE analysis_run SET status='succeeded' WHERE status='running'")
            return c.execute("SELECT id FROM claim_analysis()").fetchone()["id"]
    def runtime(rid):
        with db() as c:
            c.execute("UPDATE analysis_run SET status='succeeded' WHERE status='running' AND id<>%s", (rid,))
            c.execute("UPDATE analysis_run SET status='running' WHERE id=%s", (rid,))
        response = client.get(f"/internal/{rid}/input", headers={"Authorization": "Bearer " + token(rid)})
        assert response.status_code == 200
        return response.json["runtime"].get("skills", [])

    assert save(alice, "alpha", "Original instructions").status_code == 302
    assert save(bob, "alpha", "Bob private instructions").status_code == 302
    assert client.post("/settings/skills", headers=alice, data={"action": "toggle", "name": "alpha", "enabled": "1"}).status_code == 302
    shared = client.post("/storage", headers=alice, data={"name": "Shared"}).location
    assert client.post(shared + "/sharing", headers=alice, data={"member": "bob", "role": "editor"}).status_code == 302
    alice_path = client.post("/sessions", headers=alice, data={"storage": shared.split('/')[-1]}).location
    bob_path = client.post("/sessions", headers=bob, data={"storage": shared.split('/')[-1]}).location
    assert client.get(alice_path, headers=bob).status_code == 404
    assert client.get(bob_path, headers=alice).status_code == 404
    first = submit(alice_path, alice)
    assert save(alice, "alpha", "Updated instructions", edit="1").status_code == 302
    snapshot = runtime(first)
    assert any(skill["name"] == "alpha" and "Original instructions" in str(skill) for skill in snapshot)
    assert "Bob private instructions" not in str(snapshot)
    bob_run = submit(bob_path, bob)
    assert "Bob private instructions" in str(runtime(bob_run))
    assert "Original instructions" not in str(runtime(bob_run))
    assert client.post(alice_path + "/settings", headers=alice, data={"skills_selection": "1"}).status_code == 302
    assert not settings(alice_path).get("skills")
    assert client.post(alice_path, headers=alice, data={"key": str(uuid4()), "prompt": "/skill:missing do work"}).status_code in (400, 404, 409)
    empty_run = submit(alice_path, alice)
    assert not runtime(empty_run)
    assert client.post(alice_path + "/settings", headers=alice, data={"skills_selection": "1", "skills": "alpha"}).status_code == 302
    chosen = submit(alice_path, alice)
    assert "Updated instructions" in str(runtime(chosen))
    assert save(alice, "alpha", "Unexpected overwrite", draft="1").status_code in (400, 409)
    assert "Updated instructions" in str(runtime(chosen))
    assert client.post("/settings/skills", headers=alice, data={"action": "delete", "name": "alpha"}).status_code == 302
    assert "Updated instructions" in str(runtime(chosen))
    assert b"Bob private instructions" in client.get("/settings/skills", headers=bob).data
    draft = {"name": "proposed", "description": "Draft from conversation", "body": "Draft instructions"}
    with db() as c:
        c.execute("UPDATE analysis_run SET status='succeeded',interaction=%s WHERE id=%s", (Jsonb({"skill_draft": draft}), first))
    page = client.get(alice_path, headers=alice)
    assert b"Save and enable in this chat" in page.data
    with db() as c:
        assert not c.execute("SELECT 1 FROM personal_skill WHERE owner_id='alice' AND name='proposed'").fetchone()
    assert save(alice, "proposed", "Draft instructions", draft="1", source_session=alice_path.split("/")[-1]).status_code == 302
    with db() as c:
        assert c.execute("SELECT 1 FROM personal_skill WHERE owner_id='alice' AND name='proposed'").fetchone()
    page = client.get(alice_path, headers=alice).text
    assert "Update existing skill" in page
    with db() as c:
        c.execute("UPDATE personal_skill SET body='Edited elsewhere',enabled=false WHERE owner_id='alice' AND name='proposed'")
    digest = page.split('name="replace" value="')[1].split('"')[0]
    source = alice_path.split("/")[-1]
    assert save(alice, "proposed", "Draft instructions", draft="1", replace=digest, source_session=source).status_code == 409
    page = client.get(alice_path, headers=alice).text
    assert "-Edited elsewhere" in page and "+Draft instructions" in page
    digest = page.split('name="replace" value="')[1].split('"')[0]
    assert save(bob, "proposed", "Draft instructions", draft="1", replace=digest).status_code == 409
    assert save(alice, "proposed", "Draft instructions", draft="1", replace=digest, source_session=source).status_code == 302
    with db() as c:
        assert c.execute("""SELECT enabled FROM personal_skill WHERE owner_id='alice' AND name='proposed'
            AND body='Draft instructions'""").fetchone()["enabled"]
    # A session predating skill selections resolves the account defaults at submission.
    with db() as c:
        c.execute("UPDATE analysis_session SET tool_settings=tool_settings-'skills' WHERE id=%s", (bob_path.split('/')[-1],))
    legacy_run = submit(bob_path, bob)
    assert "Bob private instructions" in str(runtime(legacy_run))
    # Legacy runtime data retains built-ins; explicit empty selections do not.
    os.environ.setdefault("RUN_URL", "http://localhost/unused")
    os.environ.setdefault("RUN_TOKEN", "fixture")
    from service.worker import selected_skills, RunFailure
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        _, names = selected_skills({}, root, "/skill:skill-creator create a skill")
        assert {"workspace-reports", "skill-creator"} <= names
        _, names = selected_skills({"skills": []}, root, "ordinary message")
        assert not names
        try:
            selected_skills({"skills": []}, root, "/skill:skill-creator create")
        except RunFailure:
            pass
        else:
            raise AssertionError("unselected explicit skill accepted")
    print("Skill ownership, defaults, selection, drafts, and run snapshots passed.")


if __name__ == "__main__":
    main()

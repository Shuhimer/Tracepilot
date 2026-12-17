"""Project roles: owner, project administrator, developer, project viewer and global viewer."""
import base64
import json
import os
import tempfile
import uuid
from io import BytesIO
from werkzeug.security import generate_password_hash

USERS = ["alice", "bob", "carol", "dave", "erin", "operator"]
os.environ.update(USERS_JSON=json.dumps({u: generate_password_hash("pw") for u in USERS}),
                  ADMIN_USERS_JSON='["operator"]', VIEWER_USERS_JSON='["erin"]',
                  WORKER_SECRET=uuid.uuid4().hex, PUBLIC_ORIGIN="https://test",
                  MODEL_ID="test-model", MODEL_KEY="test", MODEL_URL="http://localhost/unused")
from service.app import app, db


def transfer(client, owner, developer, manager, viewer, global_viewer, admin):
    """Only the owner or a site administrator hands a workspace to one of its members."""
    name = "Transfer me"
    loc = client.post("/storage", data={"name": name}, headers=owner).location
    sid = loc.split("/")[-1]
    for member, role in (("bob", "editor"), ("carol", "admin"), ("dave", "viewer")):
        assert client.post(loc + "/sharing", headers=owner, data={"member": member, "role": role}).status_code == 302
    chat = client.post("/sessions", headers=owner, data={"storage": sid}).location.split("/")[-1]

    def hand(who, member, confirmation=name):
        return client.post(loc + "/owner", headers=who, data={"member": member, "confirm_name": confirmation}).status_code
    assert b"Transfer ownership" in client.get(loc, headers=owner).data
    assert b"Transfer ownership" not in client.get(loc, headers=manager).data
    for who in (manager, developer, viewer, global_viewer):
        assert hand(who, "carol") == 404
    assert hand(owner, "carol", name + "x") == 400
    assert hand(owner, "nobody") == 400 and hand(owner, "alice") == 400
    assert hand(owner, "carol") == 303
    with db() as c:
        assert c.execute("SELECT owner_id FROM personal_storage WHERE id=%s", (sid,)).fetchone()["owner_id"] == "carol"
        roles = {r["member_id"]: r["role"] for r in c.execute(
            "SELECT member_id,role FROM workspace_share WHERE storage_id=%s", (sid,))}
    assert roles == {"alice": "admin", "bob": "editor", "dave": "viewer"}, roles
    # The former owner keeps their chat and administrator powers; the new owner may remove them.
    assert client.get(f"/sessions/{chat}", headers=owner).status_code == 200
    assert hand(owner, "bob") == 404
    assert client.post(loc + "/sharing", headers=manager, data={"member": "alice", "role": "remove"}).status_code == 302
    assert client.get(f"/sessions/{chat}", headers=owner).status_code == 404
    # A site administrator can hand an orphaned workspace to any member.
    assert hand(admin, "dave") == 303
    with db() as c:
        assert c.execute("SELECT owner_id FROM personal_storage WHERE id=%s", (sid,)).fetchone()["owner_id"] == "dave"
        assert c.execute("SELECT role FROM workspace_share WHERE storage_id=%s AND member_id='carol'", (sid,)).fetchone()["role"] == "admin"
    # Every access change is recorded, visible to managers of the workspace and site administrators.
    with db() as c:
        actions = [(r["actor"], r["action"], r["target"]) for r in c.execute(
            "SELECT actor,action,target FROM workspace_audit WHERE storage_id=%s ORDER BY id", (sid,))]
    assert actions == [("alice", "member_added", "bob"), ("alice", "member_added", "carol"), ("alice", "member_added", "dave"),
                       ("alice", "ownership_transferred", "carol"), ("carol", "member_removed", "alice"),
                       ("operator", "ownership_transferred", "dave")], actions
    assert b"Recent changes" in client.get(loc, headers=viewer).data  # dave owns it now
    assert b"Recent changes" not in client.get(loc, headers=developer).data
    assert client.get("/admin/audit", headers=developer).status_code == 403
    assert client.get("/admin/audit", headers=global_viewer).status_code == 403
    page = client.get("/admin/audit?q=Transfer", headers=admin).get_data(as_text=True)
    assert "operator transferred ownership from carol to dave" in page, page[:2000]
    # A personal default workspace never changes hands.
    with db() as c:
        personal = c.execute("""INSERT INTO personal_storage(owner_id,name,is_personal_default) VALUES ('alice','Mine',true)
            ON CONFLICT (owner_id) WHERE is_personal_default DO UPDATE SET name=excluded.name RETURNING id,name""").fetchone()
        c.execute("INSERT INTO workspace_share VALUES (%s,'bob','editor') ON CONFLICT DO NOTHING", (personal["id"],))
    assert client.post(f"/storage/{personal['id']}/owner", headers=owner,
                       data={"member": "bob", "confirm_name": personal["name"]}).status_code == 400


def main():
    client = app.test_client()

    def headers(name):
        return {"Origin": "https://test", "Authorization": "Basic " + base64.b64encode((name + ":pw").encode()).decode()}
    owner, developer, manager, viewer, global_viewer, admin = map(headers, ("alice", "bob", "carol", "dave", "erin", "operator"))
    with tempfile.TemporaryDirectory() as root:
        os.environ["BLOB_ROOT"] = root
        name = "Project roles"
        loc = client.post("/storage", data={"name": name}, headers=owner).location
        sid = loc.split("/")[-1]
        assert client.post(loc + "/files", headers=owner, data={"file": (BytesIO(b"a,b\n1,2\n"), "data.csv")}).status_code == 302

        def grant(member, role, who=owner):
            return client.post(loc + "/sharing", headers=who, data={"member": member, "role": role})
        assert grant("bob", "editor").status_code == 302
        assert grant("carol", "admin").status_code == 302
        assert grant("dave", "viewer").status_code == 302
        assert grant("carol", "owner").status_code == 400

        # Sharing is a project-administrator task; developers and viewers cannot see or change it.
        assert grant("dave", "editor", manager).status_code == 302
        assert grant("dave", "viewer", manager).status_code == 302
        assert grant("alice", "viewer", manager).status_code == 400
        assert grant("dave", "editor", developer).status_code == 404
        assert grant("dave", "editor", viewer).status_code == 404
        assert grant("dave", "editor", global_viewer).status_code == 404
        assert b'id="sharing"' in client.get(loc, headers=manager).data
        assert b'id="sharing"' not in client.get(loc, headers=developer).data

        for who in (owner, manager, developer, viewer, global_viewer, admin):
            editable = who in (owner, manager, developer)
            page = client.get(loc, headers=who).data
            assert (b'id="delete-workspace"' in page) == (who in (owner, manager))
            assert (b'id="discuss-file"' in page) == editable
            assert ((loc + "/memory").encode() in page) == editable
            assert client.get(loc + "/memory", headers=who).status_code == (200 if editable else 404)

        # Files: owner, project administrator and developer change them; viewers do not.
        def upload(who, filename):
            return client.post(loc + "/files", headers=who, data={"file": (BytesIO(b"x\n1\n"), filename)}).status_code
        assert upload(manager, "by-manager.csv") == 302 and upload(developer, "by-developer.csv") == 302
        assert upload(viewer, "by-viewer.csv") == 404 and upload(global_viewer, "by-global.csv") == 404
        assert upload(admin, "by-site-admin.csv") == 404

        # Global viewers read everything and change nothing; project viewers read their own projects.
        for who in (viewer, global_viewer):
            assert client.get(loc, headers=who).status_code == 200
            assert client.get(loc + "/download?path=data.csv", headers=who).data == b"a,b\n1,2\n"
        assert name.encode() in client.get("/?view=files", headers=global_viewer).data
        assert client.get("/admin/storage", headers=global_viewer).status_code == 403
        assert client.get("/admin/settings", headers=global_viewer).status_code in (403, 404)
        delete_file = {"action": "delete", "path": "data.csv"}
        assert client.post(loc + "/manage", headers=global_viewer, data=delete_file).status_code in (403, 404)
        with db() as c:
            assert c.execute("SELECT 1 FROM workspace_file WHERE storage_id=%s AND path='data.csv'", (sid,)).fetchone()

        # Chats: any editor starts one; nobody else, project administrators included, manages it.
        chat = client.post("/sessions", headers=developer, data={"storage": sid}).location
        session = chat.split("/")[-1]
        assert client.post("/sessions", headers=viewer, data={"storage": sid}).status_code in (403, 404)
        assert client.post("/sessions", headers=global_viewer, data={"storage": sid}).status_code in (403, 404)
        assert client.post(f"/sessions/{session}/title", headers=manager, data={"title": "Renamed by admin"}).status_code == 404
        assert client.post(f"/sessions/{session}/title", headers=developer, data={"title": "Renamed by owner"}).status_code == 302
        assert client.post(f"/sessions/{session}/title", headers=viewer, data={"title": "no"}).status_code == 404
        assert client.post(f"/sessions/{session}/keep", headers=manager).status_code == 404
        assert client.post(f"/sessions/{session}/keep", headers=developer).status_code == 303
        with db() as c:
            assert c.execute("SELECT title FROM analysis_session WHERE id=%s", (session,)).fetchone()["title"] == "Renamed by owner"

        # Demotion ends analysis access at once.
        assert grant("carol", "viewer").status_code == 302
        assert upload(manager, "after-demotion.csv") == 404
        assert grant("carol", "admin").status_code == 302

        # A project administrator renames and deletes the workspace; a developer cannot.
        assert client.post(loc + "/rename", headers=developer, data={"name": "x"}).status_code == 404
        assert client.post(loc + "/rename", headers=manager, data={"name": "Renamed project"}).status_code == 302
        assert client.post(f"/storage/{sid}/delete", headers=developer, data={"confirm_name": "Renamed project"}).status_code == 404
        assert client.post(f"/storage/{sid}/delete", headers=manager, data={"confirm_name": "Renamed project"}).status_code == 302
        with db() as c:
            assert not c.execute("SELECT 1 FROM personal_storage WHERE id=%s", (sid,)).fetchone()
            # The record outlives the workspace.
            assert [r["action"] for r in c.execute("""SELECT action FROM workspace_audit WHERE storage_id=%s
                AND action IN ('renamed','deleted') ORDER BY id""", (sid,))] == ["renamed", "deleted"]
        transfer(client, owner, developer, manager, viewer, global_viewer, admin)
    print("Project roles passed.")


if __name__ == "__main__":
    main()

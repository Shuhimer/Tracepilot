"""External site providers against a dedicated empty, migrated PostgreSQL database."""
import os
import sys
import tempfile
import uuid
from pathlib import Path

from werkzeug.datastructures import MultiDict

# Load a real external module:factory, with no local account configuration.
fixture_dir = tempfile.TemporaryDirectory()
package = Path(fixture_dir.name) / "site_fixture"
package.mkdir()
(package / "__init__.py").write_text('''
from service.site_identity import DirectoryUser, DirectoryDepartment, DirectoryResult

active = {"alice", "bob", "carol", "outsider", "operator"}
visible = {"alice": {"bob", "carol"}, "bob": {"alice"},
           "carol": {"alice"}, "operator": set(), "outsider": set()}
class Identity:
    def authenticate(self, request):
        user = request.headers.get("X-Fixture-User")
        return user if user in active else None
class Directory:
    def search(self, requester_id, query, department):
        users = [DirectoryUser(uid, uid.title(), "engineering")
                 for uid in sorted(visible.get(requester_id, set()) & active)
                 if query.lower() in uid.lower() and (not department or department == "engineering")]
        return DirectoryResult(users, [DirectoryDepartment("engineering", "Engineering")])
    def lookup(self, requester_id, user_id):
        if user_id in visible.get(requester_id, set()) and user_id in active:
            return DirectoryUser(user_id, user_id.title(), "engineering")
        return None
def identity(): return Identity()
def directory(): return Directory()
''')
sys.path.insert(0, fixture_dir.name)
os.environ.pop("USERS_JSON", None)
os.environ.update(ADMIN_USERS_JSON='["operator"]', WORKER_SECRET=uuid.uuid4().hex,
                  PUBLIC_ORIGIN="https://test", BLOB_ROOT=tempfile.mkdtemp())

# Provider environment configuration is intentionally explicit: the test must not
# silently exercise the built-in Basic authentication or local user directory.
os.environ["TRACEPILOT_IDENTITY_PROVIDER"] = "site_fixture:identity"
os.environ["TRACEPILOT_DIRECTORY_PROVIDER"] = "site_fixture:directory"

from service.app import app, db
import site_fixture


def main():
    client = app.test_client()
    def headers(user, origin="https://test"):
        return {"X-Fixture-User": user, "Origin": origin}
    alice, bob, carol, outsider, operator = (headers(u) for u in ("alice", "bob", "carol", "outsider", "operator"))
    assert client.get("/", headers=headers("unknown")).status_code == 401
    assert client.get("/admin/storage", headers=alice).status_code == 403
    assert client.get("/admin/storage", headers=operator).status_code == 200
    result = client.get("/directory/users?q=b&department=engineering", headers=alice)
    assert result.status_code == 200
    assert result.get_json() == {"users": [{"id": "bob", "name": "Bob", "department": "engineering"}],
                                 "departments": [{"id": "engineering", "name": "Engineering"}]}
    assert client.get("/directory/users?q=b", headers=outsider).get_json()["users"] == []
    assert client.post("/storage", headers=headers("alice", "https://elsewhere"), data={"name": "Denied"}).status_code == 403
    created = client.post("/storage", headers=alice, data={"name": "External identity"})
    assert created.status_code == 302
    loc = created.location
    sid = loc.rstrip("/").split("/")[-1]
    assert client.get(loc, headers=bob).status_code == 404
    assert client.post(loc + "/sharing", headers=alice, data={"member": "outsider", "role": "viewer"}).status_code == 400
    assert client.post(loc + "/sharing", headers=alice, data={"member": "bob", "role": "viewer"}).status_code == 302
    assert client.get(loc, headers=bob).status_code == 200
    assert client.post(loc + "/sharing", headers=bob, data={"member": "carol", "role": "viewer"}).status_code == 404
    site_fixture.active.remove("bob")
    assert client.post(loc + "/sharing", headers=alice, data={"member": "bob", "role": "remove"}).status_code == 302
    site_fixture.active.add("bob")
    assert client.get(loc, headers=bob).status_code == 404
    session = client.post("/sessions", headers=alice, data={"storage": sid})
    assert session.status_code == 302
    session_id = session.location.rstrip("/").split("/")[-1]
    with db() as c:
        rid = c.execute('''INSERT INTO analysis_run(storage_id,session_id,request_key,prompt,status,report)
            VALUES (%s,%s,%s,'report','succeeded','{"title":"External report","columns":[],"rows":[]}') RETURNING id''',
            (sid, session_id, uuid.uuid4())).fetchone()["id"]
    publish = f"/publish/{rid}"
    readers = MultiDict([("reader_picker", "1"), ("reader", "bob"), ("reader", "carol")])
    response = client.post(publish, headers=alice, data=readers)
    assert response.status_code == 302
    pub = response.location
    assert client.get(pub, headers=bob).status_code == 200
    assert client.get(pub, headers=carol).status_code == 200
    assert client.get(pub, headers=outsider).status_code == 404
    bad = MultiDict([("reader_picker", "1"), ("reader", "bob"), ("reader", "outsider")])
    assert client.post(publish, headers=alice, data=bad).status_code == 400
    assert client.get(pub, headers=carol).status_code == 200
    assert client.post(publish, headers=alice, data={"reader_picker": "1"}).status_code == 302
    assert client.get(pub, headers=bob).status_code == 404
    assert client.get(pub, headers=carol).status_code == 404
    print("site integration passed")


if __name__ == "__main__":
    main()

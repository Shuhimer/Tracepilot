"""Workspace-bound read tokens, lifecycle, read scopes and access withdrawal."""
import os
import re
from unittest.mock import patch
from uuid import uuid4

from branches import finish, history, run, session
from cancel_run import auth
from smoke import app, db, token


def main():
    os.environ.update(TRACEPILOT_INTEGRATION_API="true", MODEL_URL="http://unused.invalid/model")
    os.environ.pop("TRACEPILOT_PERSONAL_TOKENS", None)
    client = app.test_client()
    alice, bob = auth("alice"), auth("bob")
    settings = "/settings/tokens"
    assert client.get(settings, headers=alice).status_code == 404
    os.environ["TRACEPILOT_PERSONAL_TOKENS"] = "true"
    with db() as c:
        space = c.execute("INSERT INTO personal_storage(owner_id,name) VALUES ('bob','Finance') RETURNING id").fetchone()["id"]
        c.execute("INSERT INTO workspace_share VALUES (%s,'alice','editor')", (space,))
        private = c.execute("INSERT INTO personal_storage(owner_id,name) VALUES ('alice','Other') RETURNING id").fetchone()["id"]
    isolation = run(private, session(private), "Private", "queued")
    sid = session(space)
    rid = run(space, sid, "First run")
    internal = f"/internal/{rid}"
    credentials = {"Authorization": "Bearer " + token(rid)}
    assert client.get(internal+"/input", headers=credentials).status_code == 200
    path = "매출 자료/1월.txt"
    assert client.put(internal+"/file", query_string={"path": path}, headers=credentials, data=b"output").status_code == 204
    finish(client, rid, "answer", history({"type": "session", "id": str(sid)}), artifact=True)
    assert client.post(f"/publish/{rid}", headers=alice).status_code == 302
    data = {"label":"My BI", "workspace":str(space), "days":30}
    for days in (0,91,"bad"):
        assert client.post(settings, headers=alice, data=dict(data, days=days)).status_code == 400
    assert client.post(settings, headers=bob, data=dict(data, workspace=str(private))).status_code == 404

    def issue(**extra):
        page = client.post(settings, headers=alice, data=dict(data, **extra))
        assert page.status_code == 200, page.status_code
        password = re.search(r"tp_[A-Za-z0-9_-]{43}", page.text).group()
        assert password not in client.get(settings, headers=alice).text
        with db() as c:
            row = c.execute("SELECT * FROM personal_token ORDER BY created_at DESC LIMIT 1").fetchone()
            assert password not in str(row) and not row["last_used_at"]
        return {"Authorization":"Bearer " + password}, row["id"]

    url = "/api/v1"
    basic, first = issue()
    assert client.get(url+"/runs",headers={"Authorization":"Bearer   tp_invalid"}).status_code == 401
    with patch.dict(os.environ, TRACEPILOT_PERSONAL_TOKENS="false"):
        assert client.get(url+"/workspaces", headers=basic).status_code == 404
    assert client.get(settings, headers=basic).status_code == 403
    assert client.get("/admin/audit", headers=basic).status_code == 403
    assert client.post(settings, headers=basic, data=data).status_code == 403
    assert client.get(url+"/workspaces", headers=basic).json["items"] == [{"name":"Finance", "id":str(space), "role":"editor"}]
    assert [row["id"] for row in client.get(url+"/runs",headers=basic).json["items"]] == [str(rid)]
    assert client.get(url+f"/runs/{isolation}", headers=basic).status_code == 404
    files = url+f"/runs/{rid}/files"
    assert client.get(files, headers=basic).status_code == 403
    assert client.get(url+"/publications", headers=basic).status_code == 403
    with db() as c:
        assert c.execute("SELECT last_used_at FROM personal_token WHERE id=%s",(first,)).fetchone()["last_used_at"]
    revoke = f"{settings}/{first}/revoke"
    assert client.post(revoke, headers=bob).status_code == 404
    assert client.post(revoke, headers=alice).status_code == 303
    assert client.get(url+"/runs",headers=basic).status_code == 401
    audit = client.get("/admin/audit", headers=auth("operator")).text
    assert "created a read-only access token" in audit and "revoked an access token" in audit
    assert basic["Authorization"][7:] not in audit
    full, second = issue(files="on",reports="on")
    result = client.get(files, headers=full).json["items"][0]
    assert client.get(files+"?after=../", headers=full).status_code == 400
    assert client.get(files+"?limit=101", headers=full).status_code == 400
    assert client.get(url+"/publications?after=invalid", headers=full).status_code == 400
    assert result["path"] == path and result["state"] == "current"
    assert client.get(result["url"], headers=full).data == b"output"
    assert client.get(result["url"], headers=bob).status_code == 404
    publication = client.get(url+"/publications", headers=full).json["items"][0]
    report = url+"/publications/"+publication["id"]
    assert client.get(report, headers=full).json["report"]["rows"] == [[1]]
    assert client.get(report, headers=bob).status_code == 404
    with patch.object(app.extensions["tp_directory"],"lookup",return_value=None):
        assert client.get(report, headers=full).status_code == 401
    with db() as c:
        c.execute("UPDATE workspace_file SET blob=%s WHERE storage_id=%s AND path=%s", (uuid4(),space,path))
    assert client.get(result["url"], headers=full).status_code == 409
    with db() as c:
        c.execute("UPDATE personal_token SET expires_at=now() WHERE id=%s",(second,))
    assert client.get(report, headers=full).status_code == 401
    last, _ = issue(files="on",reports="on")
    with db() as c:
        c.execute("DELETE FROM workspace_share WHERE storage_id=%s", (space,))
    assert client.get(report, headers=last).status_code == 401
    with db() as c:
        c.execute("INSERT INTO workspace_share VALUES (%s,'alice','editor')", (space,))
    assert client.get(report, headers=last).status_code == 401
    downgraded, _ = issue(files="on")
    with db() as c:
        c.execute("UPDATE workspace_share SET role='viewer' WHERE storage_id=%s", (space,))
    assert client.get(files, headers=downgraded).status_code == 401
    assert client.post(settings, headers=alice, data=data).status_code == 404
    print("Personal tokens, audit, result access, expiration and revocation passed.")


if __name__ == "__main__":
    main()

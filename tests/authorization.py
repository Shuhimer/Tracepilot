"""Role table, admission and Blueprint URL contracts."""
from flask import g, url_for
from werkzeug.exceptions import Forbidden, NotFound

from smoke import app, db
from service.authorization import accessible_storage, permits, require_site_admin


def main():
    expected = {
        "owner": {"read", "analyze", "edit", "delete", "manage", "transfer"},
        "admin": {"read", "analyze", "edit", "delete", "manage"},
        "editor": {"read", "analyze", "edit", "delete"},
        "viewer": {"read"},
        "site_admin": {"read", "delete", "transfer"},
        "site_viewer": {"read"},
        "outsider": set(),
    }
    with app.test_request_context(), db() as c:
        sid = c.execute("INSERT INTO personal_storage(owner_id) VALUES ('owner') RETURNING id").fetchone()["id"]
        for role in ("admin", "editor", "viewer"):
            c.execute("INSERT INTO workspace_share VALUES (%s,%s,%s)", (sid, role, role))
        for user, allowed in expected.items():
            g.owner, g.is_admin, g.is_viewer = user, user == "site_admin", user == "site_viewer"
            role = user if user in ("owner", "admin", "editor", "viewer") else None
            try:
                require_site_admin()
                assert g.is_admin
            except Forbidden:
                assert not g.is_admin
            assert not permits(role, "unknown")
            assert permits(role, "transfer") == ("transfer" in allowed)
            for action, flags in [
                ("read", {}), ("manage", dict(owner_only=True)), ("analyze", dict(analysis=True)),
                ("edit", dict(edit=True)), ("delete", dict(edit=True, admin_delete=True)),
            ]:
                try:
                    row = accessible_storage(c, sid, **flags)
                    assert row["role"] == role and action in allowed, (user, action)
                except NotFound:
                    assert action not in allowed, (user, action)
        assert url_for("files.explore", sid=sid) == f"/storage/{sid}"
        assert url_for("reports.published", pid=sid) == f"/p/{sid}"
        assert url_for("admin.admin_storage") == "/admin/storage"
        assert url_for("chat_actions.share_conversation", sid=sid) == f"/sessions/{sid}/share"
    print("Role table and existing workspace URLs passed.")


if __name__ == "__main__":
    main()

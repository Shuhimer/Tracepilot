"""Check the default site providers and the public authentication boundary."""

import json
import os
from unittest.mock import patch
from uuid import uuid4

from werkzeug.security import generate_password_hash

from service.site_identity import DirectoryUser, ProviderUnavailable, load_site_providers, lookup_user


def main():
    environment = {"USERS_JSON": json.dumps({"alice": generate_password_hash("fixture"),
                                            "bob": generate_password_hash("fixture")}),
                   "ADMIN_USERS_JSON": '["alice"]', "WORKER_SECRET": uuid4().hex,
                   "PUBLIC_ORIGIN": "https://test"}
    with patch.dict(os.environ, environment):
        os.environ.pop("TRACEPILOT_IDENTITY_PROVIDER", None)
        os.environ.pop("TRACEPILOT_DIRECTORY_PROVIDER", None)
        from service import app as web

        client = web.app.test_client()
        directory = "/directory/users"
        denied = client.get(directory)
        assert denied.status_code == 401 and denied.headers["WWW-Authenticate"].startswith("Basic ")
        assert client.get(directory, auth=("alice", "wrong")).status_code == 401
        assert client.get(directory, headers={"X-User": "alice"}).status_code == 401
        response = client.get(directory + "?q=BO", auth=("alice", "fixture"))
        assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
        assert response.json == {"users": [{"id": "bob", "name": "bob", "department": None}], "departments": []}
        assert client.get(directory + "?department=engineering", auth=("alice", "fixture")).json["users"] == []
        assert client.get("/auth/login").status_code == 404

        class ExternalIdentity:
            def authenticate(self, request):
                return None

            def challenge(self, request):
                return None

            def login(self, request):
                return "test login", 200

            def callback(self, request):
                return "test callback", 200

        external = ExternalIdentity()
        with patch.object(web, "identity_provider", external):
            assert client.get(directory, auth=("alice", "fixture")).status_code == 503
            with patch.object(external, "authenticate", side_effect=RuntimeError):
                assert client.get(directory).status_code == 503
                assert client.get("/health").status_code == 200
                assert client.get("/auth/login").get_data(as_text=True) == "test login"
                assert client.get("/auth/callback").get_data(as_text=True) == "test callback"
                assert client.head("/auth/callback").status_code == 405
                assert client.get(f"/internal/{uuid4()}/probe").status_code == 403
            with patch.object(external, "authenticate", return_value="alice\n"):
                assert client.get(directory).status_code == 503
        with patch.object(web.directory_provider, "search", side_effect=RuntimeError):
            assert client.get(directory, auth=("alice", "fixture")).status_code == 503
        with patch.object(web.directory_provider, "lookup", return_value=DirectoryUser("alice", "Alice")):
            try:
                lookup_user(web.directory_provider, "alice", "bob")
            except ProviderUnavailable:
                pass
            else:
                raise AssertionError("Directory lookup accepted a mismatched stable ID")

    try:
        load_site_providers({})
    except KeyError as error:
        assert error.args == ("USERS_JSON",)
    else:
        raise AssertionError("Basic authentication accepted a missing user configuration")
    print("site identity passed")


if __name__ == "__main__":
    main()

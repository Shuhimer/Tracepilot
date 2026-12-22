"""New-chat connection choices: connection, project and personal precedence on a dedicated database."""
import base64
import re
from uuid import uuid4

from psycopg.types.json import Jsonb

from smoke import app, db


def headers(user):
    return {"Origin": "https://test", "Authorization": "Basic " + base64.b64encode((user + ":pw").encode()).decode()}


def main():
    client = app.test_client()
    alice, bob = headers("alice"), headers("bob")
    space = client.post("/storage", headers=alice, data={"name": "Defaults"}).location.split("/")[-1]
    client.post(f"/storage/{space}/sharing", headers=alice, data={"member": "bob", "role": "editor"})

    def add(owner, kind, label, new_chats, url="https://example.com/mcp"):
        config = {"config": {"type": "http", "url": url}} if kind == "servers" else {"url": url}
        with db() as c:
            return c.execute("""INSERT INTO runtime_connection(owner_id,kind,label,config,new_chats)
                VALUES (%s,%s,%s,%s,%s) RETURNING id""", (owner, kind, label, Jsonb(config), new_chats)).fetchone()["id"]

    on, off, agent = add(None, "servers", "On", True), add(None, "servers", "Off", False), add(None, "agents", "Agent", False)
    mine = add("alice", "servers", "Mine", True)

    def checked(user, path=None):
        page = client.get(path or f"/?space={space}", headers=user).text
        return {re.search(r'value="([^"]*)"', box)[1] for box in
                re.findall(r'<input type="checkbox" form="compose" name="(?:servers|agents)"[^>]*>', page) if " checked" in box}

    assert checked(alice) == {on, mine}
    assert checked(bob) == {on}
    # A chat opened without a visible selection uses the same defaults.
    path = client.post("/sessions", headers=alice, data={"storage": space}).location
    assert checked(alice, path) == {on, mine}

    preferences = f"/storage/{space}/preferences"
    assert client.post(preferences, headers=alice, data={"instructions": "", "connection_policy": "project",
                                                         "connections": [off, agent]}).status_code == 303
    assert client.post(preferences, headers=alice, data={"instructions": "", "connection_policy": "project",
                                                         "connections": mine}).status_code == 400
    assert checked(bob) == {off, agent}
    assert checked(alice) == {off, agent, mine}

    # Only the differences from the project are stored, so later project changes still apply.
    settings = {"tool_selection": "explicit", "save_defaults": "1", "servers": [on, off], "agents": agent}
    assert client.post(path + "/settings", headers=alice, data=settings).status_code == 302
    assert checked(alice) == {on, off, agent} == checked(alice, path)
    assert checked(bob) == {off, agent}
    with db() as c:
        assert {(r["connection_id"], r["enabled"]) for r in c.execute("SELECT * FROM connection_preference")} == {(on, True), (mine, False)}
    client.post(preferences, headers=alice, data={"instructions": "", "connection_policy": "project"})
    assert checked(alice) == {on} and not checked(bob)
    client.post(preferences, headers=alice, data={"instructions": ""})
    assert checked(bob) == {on}

    # Saving a connection suggested in a chat turns it on there and returns to the chat.
    draft = {"kind": "agents", "transport": "jsonrpc", "label": "Suggested", "url": "https://example.com/agent"}
    with db() as c:
        sid = path.split("/")[-1]
        rid = c.execute("""INSERT INTO analysis_run(session_id,storage_id,request_key,prompt,status,interaction)
            VALUES (%s,%s,%s,'connect','succeeded',%s) RETURNING id""", (sid, space, uuid4(), Jsonb({"connection_draft": draft}))).fetchone()["id"]
        proof = c.execute("""INSERT INTO connection_probe(actor,scope,kind,config,status)
            VALUES ('alice','personal','agents',%s,'passed') RETURNING id""", (Jsonb({"url": draft["url"]}),)).fetchone()["id"]
    page = f"/settings/connections/personal?new=agents&source_run={rid}"
    assert client.get(page, headers=alice).status_code == 200
    saved = client.post(page, headers=alice, data={**draft, "proof": str(proof), "new_chats": "1"})
    assert saved.status_code == 302 and saved.location.startswith(path)
    with db() as c:
        key = c.execute("SELECT id FROM runtime_connection WHERE label='Suggested' AND new_chats").fetchone()["id"]
    assert key in checked(alice, path)
    print("Connection, project and personal defaults, stored differences and chat return passed.")


if __name__ == "__main__":
    main()

"""Long-term memory regression against a dedicated, migrated PostgreSQL database."""
import os
from unittest.mock import patch

from branches import history, message, run, session
from cancel_run import auth
from smoke import CompletedJobs, app, controller, db, token

with patch.dict(os.environ, RUN_URL="http://test", RUN_TOKEN="test"):
    from service.worker import memory_instruction, memory_suggestions


ALL = object()


def notes(scope=None):
    with db() as c:
        if scope is ALL:
            return c.execute("SELECT author_id,storage_id,body,source_run_id FROM memory_note ORDER BY created_at,id").fetchall()
        return [row["body"] for row in c.execute("SELECT body FROM memory_note WHERE storage_id IS NOT DISTINCT FROM %s ORDER BY created_at,id", (scope,))]


def note_id(body):
    with db() as c:
        return str(c.execute("SELECT id FROM memory_note WHERE body=%s", (body,)).fetchone()["id"])


def job(client, rid):
    return client.get(f"/internal/{rid}/input", headers={"Authorization": "Bearer " + token(rid)}).get_json()


def main():
    os.environ.setdefault("MODEL_URL", "http://unused.invalid/model")
    client = app.test_client()
    alice, bob, carol = map(auth, ("alice", "bob", "operator"))
    with db() as c:
        storage = c.execute("INSERT INTO personal_storage(owner_id,name) VALUES ('alice','공유 분석') RETURNING id").fetchone()["id"]
        other = c.execute("INSERT INTO personal_storage(owner_id) VALUES ('alice') RETURNING id").fetchone()["id"]
    assert client.post(f"/storage/{storage}/sharing", headers=alice, data={"member": "bob", "role": "editor"}).status_code == 302
    assert client.post(f"/storage/{storage}/sharing", headers=alice, data={"member": "operator", "role": "viewer"}).status_code == 302

    def save(who, body, scope="personal", **extra):
        return client.post("/settings/memory", headers=who, data={"action": "save", "scope": str(scope), "body": body, **extra})

    # Personal notes belong to their author only.
    assert save(alice, "  Answer in Korean.  ").status_code == 302
    assert save(bob, "Bob prefers charts.").status_code == 302
    assert notes(ALL)[0]["body"] == "Answer in Korean."
    page = client.get("/settings/memory", headers=alice).data.decode()
    assert "Answer in Korean." in page and "Bob prefers charts." not in page
    alice_note = note_id("Answer in Korean.")
    assert save(bob, "hijack", id=alice_note).status_code == 404
    assert client.post("/settings/memory", headers=bob, data={"action": "delete", "scope": "personal", "id": alice_note}).status_code == 404
    assert save(alice, "", ).status_code == 400 and save(alice, "x" * 501).status_code == 400
    assert save(alice, "Answer in Korean, with tables.", id=alice_note).status_code == 302
    assert notes() == ["Answer in Korean, with tables.", "Bob prefers charts."]

    # Workspace notes are shared by editors and owners; viewers and outsiders cannot use them.
    assert save(alice, "Revenue is in KRW thousands.", storage).status_code == 302
    assert save(bob, "Exclude test stores.", storage).status_code == 302
    assert save(carol, "Viewer note", storage).status_code == 404
    assert "Revenue is in KRW thousands." not in client.get("/settings/memory", headers=carol).data.decode()
    workspace_url = f"/storage/{storage}/memory"
    assert "Revenue is in KRW thousands." not in client.get("/settings/memory", headers=bob).data.decode()
    assert client.get(workspace_url, headers=carol).status_code == 404
    assert client.post(workspace_url, headers=alice, data={"scope": "personal", "action": "save", "body": "x"}).status_code == 404
    bob_page = client.get(workspace_url, headers=bob).data.decode()
    assert "Bob prefers charts." not in bob_page
    assert "Revenue is in KRW thousands." in bob_page and "Added by alice" in bob_page
    assert save(bob, "Revenue is in KRW thousands (VAT excluded).", storage, id=note_id("Revenue is in KRW thousands.")).status_code == 302
    assert save(alice, "Wrong scope", other, id=note_id("Exclude test stores.")).status_code == 404

    # Runs receive the owner's personal notes and their workspace's notes only.
    sid = session(storage)
    first = run(storage, sid, "첫 분석")
    memory = job(client, first)["memory"]
    assert memory == {"personal": ["Answer in Korean, with tables."],
                      "workspace": ["Revenue is in KRW thousands (VAT excluded).", "Exclude test stores."]}, memory
    elsewhere = run(other, session(other), "other workspace")
    assert job(client, elsewhere)["memory"] == {"personal": ["Answer in Korean, with tables."], "workspace": []}

    # Agent suggestions are validated on the server and saved only by the user.
    header = {"type": "session", "version": 3, "id": str(sid)}
    credentials = {"Authorization": "Bearer " + token(first)}
    result = {"answer": "done", "transcript": history(header, message("u1", None, "user", "첫 분석"),
                                                     message("a1", "u1", "assistant", "done")),
              "interaction": {"memory_suggestions": [" Fiscal year starts in April. ", "Fiscal year starts in April.",
                                                     "y" * 501, 7, "Store 12 closed in 2025."]}}
    assert client.post(f"/internal/{first}/result", headers=credentials, json=result).status_code == 204
    controller.reconcile(None, CompletedJobs(), first)
    with db() as c:
        stored = c.execute("SELECT interaction FROM analysis_run WHERE id=%s", (first,)).fetchone()["interaction"]
    assert stored["memory_suggestions"] == ["Fiscal year starts in April.", "Store 12 closed in 2025."]
    chat = client.get(f"/sessions/{sid}", headers=alice).data.decode()
    assert chat.count('class="memory-suggestion"') == 2 and 'name="source_run"' in chat
    # The user edits the first suggestion before saving it; it still counts as saved.
    saved = save(alice, "Fiscal year starts in April (FY2026).", storage, source_run=first, suggestion="0")
    assert saved.status_code == 302 and saved.location.endswith(f"/sessions/{sid}#run-{first}")
    assert notes(ALL)[-1]["source_run_id"] == first and notes(ALL)[-1]["author_id"] == "alice"
    chat = client.get(f"/sessions/{sid}", headers=alice).data.decode()
    assert chat.count('class="memory-suggestion"') == 1 and "memory-saved" in chat
    assert 'name="suggestion" value="1"' in chat and 'name="suggestion" value="0"' not in chat
    # A second submission of the same suggestion saves nothing new.
    count = len(notes(ALL))
    assert save(alice, "Fiscal year starts in April.", "personal", source_run=first, suggestion="0").status_code == 302
    assert len(notes(ALL)) == count
    for bad in ("", "5", "x"):
        assert save(alice, "Store 12 closed in 2025.", source_run=first, suggestion=bad).status_code == 400
    # A suggestion cannot be saved from someone else's chat or into another workspace.
    assert save(bob, "Store 12 closed in 2025.", source_run=first, suggestion="1").status_code == 404
    assert save(alice, "Store 12 closed in 2025.", other, source_run=first, suggestion="1").status_code == 404
    # Branches keep the answer but not the pending suggestions.
    branch = client.post(f"/runs/{first}/branch", headers=alice)
    assert branch.status_code == 303
    assert 'class="memory-suggestion"' not in client.get(branch.location, headers=alice).data.decode()

    # Revocation: a former editor loses the workspace notes; they stay with the workspace.
    assert client.post(f"/storage/{storage}/sharing", headers=alice, data={"member": "bob", "role": "viewer"}).status_code == 302
    assert save(bob, "after revocation", storage).status_code == 404
    assert client.post("/settings/memory", headers=bob, data={"action": "delete", "scope": str(storage),
                                                               "id": note_id("Exclude test stores.")}).status_code == 404
    assert client.get(workspace_url, headers=bob).status_code == 404
    assert "Exclude test stores." not in client.get("/settings/memory", headers=bob).data.decode()
    assert "Exclude test stores." in notes(storage)
    assert client.post("/settings/memory", headers=alice, data={"action": "delete", "scope": str(storage),
                                                                 "id": note_id("Exclude test stores.")}).status_code == 302
    assert "Exclude test stores." not in notes(storage)

    # Each scope has a note limit and a character budget, since every run carries all notes.
    with db() as c:
        c.execute("INSERT INTO memory_note(author_id,body) SELECT 'bob','n'||g FROM generate_series(2,50) g")
    assert save(bob, "one too many").status_code == 409
    with db() as c:
        c.execute("DELETE FROM memory_note WHERE author_id='bob' AND storage_id IS NULL")
    for index in range(7):
        assert save(bob, str(index) * 500).status_code == 302
    assert "3500 of 4000 characters used" in client.get("/settings/memory", headers=bob).data.decode()
    assert save(bob, "x" * 501).status_code == 400 and save(bob, "x" * 500).status_code == 302
    assert save(bob, "y").status_code == 409
    full = note_id("0" * 500)
    assert save(bob, "0" * 499, id=full).status_code == 302 and save(bob, "z").status_code == 302
    assert save(bob, "0" * 500, id=full).status_code == 409
    # Notes saved before the budget existed are trimmed when a run is prepared.
    with db() as c:
        c.execute("INSERT INTO memory_note(author_id,storage_id,body) SELECT 'alice',%s,repeat('w',500) FROM generate_series(1,12)", (storage,))
    budget_chat = session(storage, "alice")
    workspace = job(client, run(storage, budget_chat, "budget"))["memory"]["workspace"]
    assert sum(map(len, workspace)) <= 4000 and workspace[0] == "Revenue is in KRW thousands (VAT excluded)."

    # The worker formats notes for the system prompt and screens agent output too.
    assert memory_instruction(None) == "" and memory_instruction({"personal": [], "workspace": []}) == ""
    text = memory_instruction({"personal": ["A"], "workspace": ["B"]})
    assert 'personal notes: ["A"]' in text and 'this workspace, written by its members: ["B"]' in text
    assert memory_suggestions(["a", " a ", "", 3] + [str(i) for i in range(9)]) == ["a", "0", "1", "2", "3"]
    assert memory_suggestions("a") is None and memory_suggestions([]) is None
    print("Personal and workspace memory, run injection, approved suggestions, branches and revocation passed.")


if __name__ == "__main__":
    main()

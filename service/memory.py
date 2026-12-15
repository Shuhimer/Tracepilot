"""Long-term memory: notes the user approved, added to the prompts of later runs."""
from uuid import UUID

from flask import abort, g, redirect, render_template, request, url_for

from .i18n import tr


NOTE_LIMIT = 500
SCOPE_LIMIT = 50
# Every run carries all notes of both scopes in its system prompt.
SCOPE_CHARS = 4000


def note_text(value):
    text = value.strip() if isinstance(value, str) else ""
    return text if 0 < len(text) <= NOTE_LIMIT else None


def validated_suggestions(value):
    """At most five distinct notes proposed by the agent; the user approves each one."""
    if not isinstance(value, list):
        return None
    notes = []
    for item in value:
        text = note_text(item)
        if text and text not in notes:
            notes.append(text)
    return notes[:5] or None


def for_run(c, session):
    """Personal notes of the session owner and notes of the session's workspace."""
    rows = c.execute("""SELECT m.storage_id IS NULL AS personal,m.body FROM analysis_session a
        JOIN memory_note m ON (m.storage_id IS NULL AND m.author_id=a.owner_id) OR m.storage_id=a.storage_id
        WHERE a.id=%s ORDER BY m.created_at,m.id""", (session,)).fetchall()
    return {"personal": within_budget(row["body"] for row in rows if row["personal"]),
            "workspace": within_budget(row["body"] for row in rows if not row["personal"])}


def within_budget(bodies):
    """Oldest notes first; notes saved before a limit existed cannot enlarge the prompt."""
    kept, chars = [], 0
    for body in bodies:
        if len(kept) >= SCOPE_LIMIT or chars + len(body) > SCOPE_CHARS:
            break
        kept.append(body)
        chars += len(body)
    return kept


def saved_suggestions(c, runs, owner):
    """Mark suggestions already saved from each turn so the form is not offered twice."""
    ids = [run["id"] for run in runs if (run.get("interaction") or {}).get("memory_suggestions")]
    saved = {}
    if ids:
        for row in c.execute("""SELECT source_run_id,source_suggestion FROM memory_note
                WHERE source_run_id=ANY(%s::uuid[]) AND author_id=%s AND source_suggestion IS NOT NULL""", (ids, owner)):
            saved.setdefault(row["source_run_id"], set()).add(row["source_suggestion"])
    for run in runs:
        run["saved_memory"] = saved.get(run["id"], set())


def usage(c, storage, owner):
    if storage:
        return c.execute("""SELECT count(*) AS notes,coalesce(sum(length(body)),0) AS chars FROM memory_note
            WHERE storage_id=%s""", (storage,)).fetchone()
    return c.execute("""SELECT count(*) AS notes,coalesce(sum(length(body)),0) AS chars FROM memory_note
        WHERE storage_id IS NULL AND author_id=%s""", (owner,)).fetchone()


def ensure_capacity(c, storage, body, replacing=None):
    """Serialize writes to one scope, then keep it within the note and prompt budgets."""
    c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
              (f"memory:{storage}" if storage else f"memory:personal:{g.owner}",))
    used = usage(c, storage, g.owner)
    chars, notes = used["chars"], used["notes"]
    if replacing:
        old = c.execute("SELECT length(body) AS n FROM memory_note WHERE id=%s", (replacing,)).fetchone()
        chars -= old["n"] if old else 0
    elif notes >= SCOPE_LIMIT:
        abort(409, description=tr("The note limit for this scope has been reached."))
    if chars + len(body) > SCOPE_CHARS:
        abort(409, description=tr("This memory is full. Shorten or delete notes to save more."))


def editable_storage(c, storage):
    """Editors and owners manage workspace notes; the lock orders this with revocation."""
    store = c.execute("SELECT id,name FROM personal_storage WHERE id=%s FOR SHARE", (storage,)).fetchone()
    if not store or not c.execute("""SELECT 1 FROM workspace_access WHERE storage_id=%s AND member_id=%s
            AND role IN ('editor','admin','owner')""", (storage, g.owner)).fetchone():
        abort(404)
    return store


def parse_uuid(value):
    try:
        return UUID(value)
    except (TypeError, ValueError):
        abort(400)


def init_app(app, db):
    @app.route("/storage/<uuid:sid>/memory", methods=["GET", "POST"], endpoint="workspace_memory")
    @app.route("/settings/memory", methods=["GET", "POST"])
    def manage_memory(sid=None):
        with db() as c:
            if request.method == "GET":
                store = editable_storage(c, sid) if sid else None
                if store:
                    notes = c.execute("""SELECT id,author_id,body FROM memory_note
                        WHERE storage_id=%s ORDER BY created_at,id""", (sid,)).fetchall()
                else:
                    notes = c.execute("""SELECT id,body FROM memory_note
                        WHERE storage_id IS NULL AND author_id=%s ORDER BY created_at,id""", (g.owner,)).fetchall()
                return render_template("memory.html", store=store, current=store, notes=notes, budget=SCOPE_CHARS,
                                       view="files" if store else "memory",
                                       used=sum(len(note["body"]) for note in notes),
                                       notice=tr(request.args["notice"]) if request.args.get("notice") in
                                       ("Note saved.", "Note deleted.") else None)

            action = request.form.get("action")
            scope = request.form.get("scope", "personal")
            storage = None if scope == "personal" else parse_uuid(scope)
            if sid and storage != sid:
                abort(404)
            if storage:
                editable_storage(c, storage)
            if action == "save":
                body = note_text(request.form.get("body"))
                if body is None:
                    abort(400, description=tr("Enter a note of up to 500 characters."))
                if request.form.get("id"):
                    target = parse_uuid(request.form["id"])
                    ensure_capacity(c, storage, body, replacing=target)
                    if storage:
                        updated = c.execute("""UPDATE memory_note SET body=%s,updated_at=now()
                            WHERE id=%s AND storage_id=%s RETURNING id""", (body, target, storage)).fetchone()
                    else:
                        updated = c.execute("""UPDATE memory_note SET body=%s,updated_at=now()
                            WHERE id=%s AND storage_id IS NULL AND author_id=%s RETURNING id""",
                            (body, target, g.owner)).fetchone()
                    if not updated:
                        abort(404)
                else:
                    source_run = source_session = None
                    if request.form.get("source_run"):
                        # A suggestion is saved from a turn of the user's own chat, into
                        # their personal memory or the workspace of that chat.
                        source_run = parse_uuid(request.form["source_run"])
                        origin = c.execute("""SELECT a.id,a.storage_id FROM analysis_run r
                            JOIN authorized_session a ON a.id=r.session_id
                            WHERE r.id=%s AND a.owner_id=%s AND a.expires_at>now()""",
                            (source_run, g.owner)).fetchone()
                        if not origin or (storage and storage != origin["storage_id"]):
                            abort(404)
                        source_session = origin["id"]
                        try:
                            suggestion = int(request.form.get("suggestion", ""))
                        except ValueError:
                            abort(400)
                        if not 0 <= suggestion < 5:
                            abort(400)
                    if source_run and c.execute("""SELECT 1 FROM memory_note
                            WHERE author_id=%s AND source_run_id=%s AND source_suggestion=%s""",
                            (g.owner, source_run, suggestion)).fetchone():
                        return redirect(url_for("conversation", sid=source_session, _anchor=f"run-{source_run}"))
                    ensure_capacity(c, storage, body)
                    # Saving a suggestion again (a double click or a stale page) changes nothing.
                    c.execute("""INSERT INTO memory_note(author_id,storage_id,body,source_run_id,source_suggestion)
                        VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                        (g.owner, storage, body, source_run, suggestion if source_run else None))
                    if source_session:
                        return redirect(url_for("conversation", sid=source_session, _anchor=f"run-{source_run}"))
                notice = "Note saved."
            elif action == "delete":
                target = parse_uuid(request.form.get("id"))
                if storage:
                    deleted = c.execute("DELETE FROM memory_note WHERE id=%s AND storage_id=%s RETURNING id",
                                        (target, storage)).fetchone()
                else:
                    deleted = c.execute("""DELETE FROM memory_note WHERE id=%s AND storage_id IS NULL
                        AND author_id=%s RETURNING id""", (target, g.owner)).fetchone()
                if not deleted:
                    abort(404)
                notice = "Note deleted."
            else:
                abort(400)
        if storage:
            return redirect(url_for("workspace_memory", sid=storage, notice=notice))
        return redirect(url_for("manage_memory", notice=notice))

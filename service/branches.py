import json
from uuid import uuid4

from flask import abort, g, jsonify, redirect, request, url_for
from psycopg.types.json import Jsonb

from .i18n import tr


DELEGATED_RESULT_PREFIX = "\n\nUse the selected agents' results when answering. Answer in the user’s language.\n"


def checkpoint_id(transcript):
    """Pi appends session entries and reloads its last entry as the active leaf."""
    header, _, body = transcript.rstrip("\n").partition("\n")
    try:
        header = json.loads(header)
        if not isinstance(header, dict) or header.get("type") != "session" or not isinstance(header.get("id"), str):
            return None
        # A handled extension command can complete before pi writes its first entry.
        if not body:
            return ""
        leaf = json.loads(body.rsplit("\n", 1)[-1])
    except ValueError:
        return None
    if isinstance(leaf, dict) and isinstance(leaf.get("id"), str) and leaf["id"]:
        return leaf["id"]
    return None


def user_text(message):
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(part["text"] for part in content if part.get("type") == "text")
    return ""


def legacy_boundary(entries, runs, target):
    """Match older print-mode turns to persisted Pi user messages in order."""
    position = next(i for i, run in enumerate(runs) if run["id"] == target)
    messages = [(index, entry["message"]) for index, entry in enumerate(entries)
                if entry.get("type") == "message" and isinstance(entry.get("message"), dict)]
    users = [(index, user_text(message)) for index, message in messages if message.get("role") == "user"]
    if len(users) <= position:
        return None
    for run, (_, text) in zip(runs[:position + 1], users):
        prompt = run["prompt"]
        if text != prompt and not ("@agent:" in prompt and text.startswith(prompt + DELEGATED_RESULT_PREFIX)):
            return None

    start = users[position][0]
    stop = users[position + 1][0] if position + 1 < len(users) else len(entries)
    terminal = [(index, message) for index, message in messages if start < index < stop]
    if not terminal or terminal[-1][1].get("role") != "assistant":
        return None
    end = terminal[-1][0] + 1
    # Legacy JSONL does not indicate whether changes between turns were written
    # after the selected answer or while preparing the next prompt.
    if any(entry.get("type") in {"compaction", "context_edit", "branch_summary"} for entry in entries[end:stop]):
        return None
    return end


def branch_transcript(transcript, runs, target, branch_id):
    if not transcript:
        return None
    lines = transcript.rstrip("\n").split("\n")
    try:
        header = json.loads(lines[0])
        if not isinstance(header, dict) or header.get("type") != "session" or not isinstance(header.get("id"), str):
            return None
        run = next(run for run in runs if run["id"] == target)
        checkpoint = run["transcript_checkpoint"]
        if checkpoint == "":
            end = 0
        elif checkpoint is not None:
            end = next((i for i, line in enumerate(lines[1:], 1) if json.loads(line).get("id") == checkpoint), None)
        else:
            entries = [json.loads(line) for line in lines[1:]]
            # Before per-turn markers, the newest success still owns the stored transcript.
            if run == runs[-1] and (entries or run["prompt"].startswith("/") and run.get("rpc_run")):
                end = len(entries)
            else:
                end = legacy_boundary(entries, runs, target)
    except (ValueError, TypeError, AttributeError, KeyError, RecursionError):
        return None
    if end is None:
        return None
    header["id"] = str(branch_id)
    header.pop("parentSession", None)
    return "\n".join([json.dumps(header), *lines[1:end + 1], ""])


def copy_turns(c, sid, runs, checkpoint):
    # Keep the relative order of historical turns even when created_at ties.
    ids = sorted(uuid4() for _ in runs)
    c.execute("""WITH copies AS (
            SELECT * FROM unnest(%s::uuid[], %s::uuid[]) AS map(original_id, new_id)
        ), inherited_runs AS (
            INSERT INTO analysis_run(id,session_id,storage_id,request_key,prompt,status,created_at,
                answer,report,interaction,transcript_checkpoint,inherited,
                started_at,worker_started_at,execution_started_at,first_text_at,finalizing_at,finished_at,
                input_manifest_captured,run_model_id,run_reasoning_effort)
            SELECT copies.new_id,%s,r.storage_id,coalesce(question.new_id,gen_random_uuid()),r.prompt,r.status,
                r.created_at,r.answer,r.report,r.interaction - 'connection_draft' - 'skill_draft' - 'memory_suggestions',
                CASE WHEN r.id=%s THEN %s ELSE r.transcript_checkpoint END,true,
                r.started_at,r.worker_started_at,r.execution_started_at,r.first_text_at,r.finalizing_at,r.finished_at,
                r.input_manifest_captured,r.run_model_id,r.run_reasoning_effort
            FROM copies JOIN analysis_run r ON r.id=copies.original_id
            LEFT JOIN copies question ON question.original_id=r.request_key
            RETURNING id
        ), events AS (
            INSERT INTO chat_event(run_id,kind,body)
            SELECT copied.id,e.kind,e.body FROM copies JOIN inherited_runs copied ON copied.id=copies.new_id
            JOIN chat_event e ON e.run_id=copies.original_id ORDER BY e.id
        ), inputs AS (
            INSERT INTO run_input_file(run_id,path,blob,legacy_id,size_bytes,virtual)
            SELECT copied.id,f.path,f.blob,f.legacy_id,f.size_bytes,f.virtual
            FROM copies JOIN inherited_runs copied ON copied.id=copies.new_id
            JOIN run_input_file f ON f.run_id=copies.original_id
        ), outputs AS (
            INSERT INTO run_output_file(run_id,path,blob,size_bytes,action)
            SELECT copied.id,f.path,f.blob,f.size_bytes,f.action
            FROM copies JOIN inherited_runs copied ON copied.id=copies.new_id
            JOIN run_output_file f ON f.run_id=copies.original_id
        ), live_inputs AS (
            INSERT INTO run_rpc_input(run_id,id,kind,text,fingerprint,expires_at,status)
            SELECT copied.id,gen_random_uuid(),i.kind,i.text,''::bytea,now(),i.status
            FROM copies JOIN inherited_runs copied ON copied.id=copies.new_id
            JOIN run_rpc_input i ON i.run_id=copies.original_id
            WHERE i.kind IN ('steer','follow_up') AND i.status='accepted' ORDER BY i.sequence
        )
        INSERT INTO run_preview(run_id,path,kind,body)
        SELECT copied.id,p.path,p.kind,p.body FROM copies JOIN inherited_runs copied ON copied.id=copies.new_id
        JOIN run_preview p ON p.run_id=copies.original_id""", ([run["id"] for run in runs], ids, sid, runs[-1]["id"], checkpoint))


def lineage(c, session, owner):
    """Visible parent and child branches; expired or deleted sessions are omitted."""
    # The caller already has analysis access to the branch workspace.
    parent = c.execute("""SELECT a.id,a.title,a.owner_id FROM authorized_session a
        WHERE a.id=%s AND a.expires_at>now() AND (a.owner_id=%s OR
            (a.shared_at IS NOT NULL AND a.storage_id=%s))""", (session["parent_session_id"], owner, session["storage_id"])).fetchone() \
        if session.get("parent_session_id") else None
    children = c.execute("""SELECT a.id,a.title FROM authorized_session a
        LEFT JOIN analysis_run r ON r.id=a.branched_from_run_id
        WHERE a.parent_session_id=%s AND a.owner_id=%s AND a.expires_at>now()
        ORDER BY r.created_at NULLS LAST,a.id LIMIT 20""", (session["id"], owner)).fetchall()
    return {"parent": parent, "branches": children}


class BranchUnavailable(Exception):
    def __init__(self, session, run):
        super().__init__()
        self.session, self.run = session, run


# The caller's own chat, or with shared=True also a chat shared with a workspace the caller can analyze in.
SOURCE = """r.id=%s AND a.expires_at>now() AND r.status='succeeded' AND (a.owner_id=%s OR (%s AND a.shared_at IS NOT NULL
    AND EXISTS (SELECT FROM workspace_access w WHERE w.storage_id=a.storage_id AND w.member_id=%s
                AND w.role IN ('owner','admin','editor'))))"""


def locked_source(c, rid, owner, shared=False):
    """The succeeded turn's chat, locked in the order workspace revocation uses."""
    space = c.execute("""SELECT a.storage_id FROM analysis_run r JOIN authorized_session a ON a.id=r.session_id
        WHERE """ + SOURCE, (rid, owner, shared, owner)).fetchone()
    if not space:
        abort(404)
    # Recheck authorization after taking the lock shared with workspace revocation.
    c.execute("SELECT id FROM personal_storage WHERE id=%s FOR SHARE", (space["storage_id"],))
    source = c.execute("""SELECT a.id,a.owner_id,a.storage_id,a.dataset_id,a.tool_settings,a.transcript,a.title
        FROM analysis_run r JOIN authorized_session a ON a.id=r.session_id
        WHERE """ + SOURCE + " FOR SHARE OF a", (rid, owner, shared, owner)).fetchone()
    if not source:
        abort(404)
    return source


def branch_title(source):
    return tr("Branch of {title}").format(title=source["title"])[:100] if source["title"] else None


def create_branch(c, rid, source, owner=None, settings=None):
    """Copy turns up to rid into a new chat of owner; another member's chat gets owner's own tool settings."""
    runs = c.execute("""SELECT id,prompt,transcript_checkpoint,
        EXISTS (SELECT 1 FROM run_rpc WHERE run_id=analysis_run.id) AS rpc_run FROM analysis_run
        WHERE session_id=%s AND status='succeeded' ORDER BY created_at,id""", (source["id"],)).fetchall()
    branch_id = uuid4()
    transcript = branch_transcript(source["transcript"], runs, rid, branch_id)
    if transcript is None:
        raise BranchUnavailable(source["id"], rid)
    owner = owner or source["owner_id"]
    c.execute("""INSERT INTO analysis_session(id,owner_id,storage_id,dataset_id,tool_settings,transcript,title,
            parent_session_id,branched_from_run_id)
        SELECT %s,%s,storage_id,dataset_id,coalesce(%s,tool_settings),%s,%s,id,%s FROM analysis_session WHERE id=%s""",
        (branch_id, owner, None if settings is None else Jsonb(settings), transcript, branch_title(source), rid, source["id"]))
    position = next(i for i, run in enumerate(runs) if run["id"] == rid)
    copy_turns(c, branch_id, runs[:position + 1], checkpoint_id(transcript))
    return branch_id


def respond(url):
    if request.accept_mimetypes.best == "application/json":
        return jsonify(url=url), 201
    return redirect(url, code=303)


def unavailable(error):
    """Browsers return to the turn with an explanation; API clients get a conflict."""
    if request.accept_mimetypes.best == "text/html":
        endpoint = "shared_conversation" if getattr(error, "shared", False) else "conversation"
        return redirect(url_for(endpoint, sid=error.session, notice="branch-unavailable",
                                _anchor=f"run-{error.run}"), code=303)
    abort(409, description=tr("The conversation history for this turn is unavailable."))


def init_app(app, db, default_settings):
    @app.post("/runs/<uuid:rid>/branch")
    def branch_conversation(rid):
        try:
            with db() as c:
                source = locked_source(c, rid, g.owner, shared=True)
                foreign = source["owner_id"] != g.owner
                # Another member's connections and skills are theirs; start from the caller's defaults.
                try:
                    branch_id = create_branch(c, rid, source, g.owner,
                                              default_settings(c, source["storage_id"]) if foreign else None)
                except BranchUnavailable as error:
                    error.shared = foreign
                    raise
        except BranchUnavailable as error:
            return unavailable(error)
        return respond(url_for("conversation", sid=branch_id))

    @app.post("/runs/<uuid:rid>/revise")
    def revise_prompt(rid):
        """Branch before a turn and reopen its prompt for editing; the source chat is unchanged."""
        try:
            with db() as c:
                source = locked_source(c, rid, g.owner)
                previous = c.execute("""SELECT p.id FROM analysis_run p, analysis_run r
                    WHERE r.id=%s AND p.session_id=r.session_id AND p.status='succeeded'
                      AND (p.created_at,p.id)<(r.created_at,r.id)
                    ORDER BY p.created_at DESC,p.id DESC LIMIT 1""", (rid,)).fetchone()
                if previous:
                    branch_id = create_branch(c, previous["id"], source)
                else:
                    # Editing the first turn starts an empty chat linked to the source.
                    branch_id = c.execute("""INSERT INTO analysis_session(owner_id,storage_id,dataset_id,tool_settings,title,
                            parent_session_id,branched_from_run_id)
                        SELECT owner_id,storage_id,dataset_id,tool_settings,%s,id,%s FROM analysis_session WHERE id=%s
                        RETURNING id""", (branch_title(source), rid, source["id"])).fetchone()["id"]
        except BranchUnavailable as error:
            error.run = rid
            return unavailable(error)
        return respond(url_for("conversation", sid=branch_id, draft=rid))

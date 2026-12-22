from . import mcp_oauth, mcp_tools, run_modes
from .i18n import tr, get_language
from . import blobs, branches, catalog, memory, run_rpc, system_settings, user_skills, turn_usage, run_files
from .authorization import EDITORS, READABLE_SESSION, accessible_storage, readable_params, record_workspace_access, visible_stores
from .files_routes import file_response, mounted_file, personal_space
from .db import db
from itertools import groupby
from uuid import UUID, uuid4
from psycopg.types.json import Jsonb
from flask import abort, g, redirect, render_template, request, url_for
from .workspace_routes import recent_sessions
from .artifact_routes import preview_items
import psycopg


def selected_tools(c, storage_id):
    c.execute("SELECT pg_advisory_xact_lock_shared(51983419)")
    labels,defaults=catalog.available(c,g.owner,storage_id)
    model=request.form.get("model","")
    if model and model not in labels["models"]: abort(400)
    effort=request.form.get("reasoning_effort","")
    if effort not in ("","low","medium","high"): abort(400)
    settings={"model":model,"reasoning_effort":effort,"language":get_language()}
    profile = request.form.get("runtime_profile", "")
    if profile:
        if not c.execute("""SELECT 1 FROM runtime_profile p WHERE id=%s AND
            (NOT p.restricted OR
             EXISTS(SELECT 1 FROM runtime_profile_workspace w WHERE w.profile_id=p.id AND w.storage_id=%s))""", (profile, storage_id)).fetchone(): abort(400)
        settings["runtime_profile"] = profile
    for group in ("packages","servers","agents"):
        available=labels[group]
        selected=set(request.form.getlist(group))
        if selected-available.keys(): abort(400)
        if group!="packages" and not selected and not request.form.get("tool_selection"):
            selected=set(defaults[group])
        settings[group]=sorted(selected)
    if request.form.get("skills_selection") or request.form.getlist("skills"):
        selected=set(request.form.getlist("skills"))
        if any(not user_skills.valid_name(name) for name in selected): abort(400)
        settings["skills"]=[name for name in defaults["skills"] if name in selected]
    if request.form.get("save_defaults")=="1":
        catalog.save_defaults(c,g.owner,storage_id,settings)
    return settings


def set_submission_language(c, sid, key):
    # Keep idempotent retries from changing the settings of an existing run.
    c.execute("""UPDATE analysis_session SET tool_settings=jsonb_set(tool_settings, '{language}', to_jsonb(%s::text))
        WHERE id=%s AND owner_id=%s AND expires_at>now()
        AND NOT EXISTS (SELECT 1 FROM analysis_run WHERE session_id=%s AND request_key=%s)""",
        (get_language(),sid,g.owner,sid,key))


def chat_prompt(c, sid=None):
    run_modes.select_mode(c, request.form.get("execution_mode","agent"))
    prompt = request.form["prompt"]
    commands = []
    if sid and run_rpc.SLASH.match(prompt.strip()) and not prompt.strip().startswith("/skill:"):
        session = c.execute("""SELECT tool_settings FROM authorized_session WHERE id=%s
            AND owner_id=%s AND expires_at>now() FOR UPDATE""", (sid,g.owner)).fetchone()
        if not session: abort(404)
        commands = run_rpc.commands_for(c,sid,session["tool_settings"].get("packages",[]))
    return run_rpc.prompt(c,None,prompt,commands=commands)


def submit_analysis(c,sid,key,prompt):
    session=c.execute("SELECT tool_settings FROM analysis_session WHERE id=%s AND owner_id=%s",(sid,g.owner)).fetchone()
    waiting=mcp_oauth.needing_login(c,g.owner,session["tool_settings"]) if session else []
    if waiting:
        abort(409,description=tr("Sign in to {names} in My connections, or turn it off in Tool settings.").format(
            names=", ".join(row["label"] for row in waiting)))
    try:
        c.execute("SELECT submit_analysis(%s,%s,%s,%s)",(g.owner,sid,key,prompt))
    except psycopg.errors.InvalidParameterValue as exc:
        if exc.diag.message_primary == "organization policy":
            abort(403,description=tr('This organization does not allow the selected model, tools or runtime.'))
        abort(400,description=tr('This skill is unavailable.'))


def create_session():
    with db() as c:
        if request.form.get("storage"):
            store=accessible_storage(c,request.form["storage"],lock=True,analysis=True)
        else:
            store=personal_space(c)
        reference=request.form.get("reference","")
        if reference and not c.execute("SELECT 1 FROM workspace_file WHERE storage_id=%s AND path=%s",(store["id"],reference)).fetchone():
            opened=mounted_file(c,store,reference)
            if not opened: abort(404)
            opened[0].close()
        if "prompt" in request.form:
            prompt=chat_prompt(c)
            try: key=UUID(request.form["key"])
            except ValueError: abort(400)
            c.execute("INSERT INTO analysis_session(id,owner_id,storage_id,tool_settings) VALUES (%s,%s,%s,%s) ON CONFLICT (id) DO NOTHING",(key,g.owner,store["id"],Jsonb(selected_tools(c,store["id"]))))
            row=c.execute("SELECT id FROM analysis_session WHERE id=%s AND owner_id=%s AND storage_id=%s AND expires_at>now()",(key,g.owner,store["id"])).fetchone()
            if not row: abort(409)
            set_submission_language(c,key,key)
            try: submit_analysis(c,key,key,prompt)
            except psycopg.errors.RaiseException: abort(409)
        else:
            row=c.execute("INSERT INTO analysis_session(owner_id,storage_id,tool_settings) VALUES (%s,%s,%s) RETURNING id",(g.owner,store["id"],Jsonb(selected_tools(c,store["id"])))).fetchone()
    return redirect(url_for("conversation",sid=row["id"],reference=reference or None))


def add_run_lifecycle(c, runs):
    turn_usage.add_turn_usage(c, runs)
    ratings = {row["run_id"]: row for row in c.execute("""SELECT q.*,ARRAY(SELECT path FROM answer_rating_file f
        WHERE f.run_id=q.run_id ORDER BY path) AS files FROM answer_rating q WHERE run_id=ANY(%s)""", ([run["id"] for run in runs],))}
    for run in runs:
        run["rating"] = ratings.get(run["id"])
    queue_reason = None
    if any(run["status"] == "queued" and not run["workspace_busy"] for run in runs):
        capacity = system_settings.current_settings(c)["max_runtimes"]
        occupied = c.execute("""SELECT (SELECT count(*) FROM analysis_run WHERE status='running') +
            (SELECT count(*) FROM connection_probe WHERE kind IN ('servers','runtime') AND status='running') AS total""").fetchone()["total"]
        if capacity == 0:
            queue_reason = "runtimes_paused"
        elif occupied >= capacity:
            queue_reason = "runtime_capacity"
        else:
            queue_reason = "awaiting_admission"

    # Only eligible requests compete for a slot. Resolve each policy once per poll.
    queued = [run["id"] for run in runs if run["status"] == "queued"]
    positions = {row["id"]: row for row in c.execute("""WITH candidates AS (
        SELECT o.id,o.storage_id,o.created_at,a.owner_id FROM analysis_run o
        JOIN analysis_session a ON a.id=o.session_id WHERE o.status='queued' AND a.expires_at>now()
          AND NOT o.cancel_requested AND NOT o.access_revoked AND NOT o.inherited
    ), policies AS MATERIALIZED (
        SELECT owner_id,storage_id,usage_block_reason(owner_id,storage_id) AS blocked
        FROM (SELECT DISTINCT owner_id,storage_id FROM candidates) pairs
    ), waiting AS (
        SELECT c.*,p.blocked FROM candidates c JOIN policies p USING (owner_id,storage_id)
    ), busy AS (
        SELECT storage_id FROM analysis_run WHERE status='running'
    ), ready AS (
        SELECT DISTINCT ON (storage_id) storage_id,created_at,id FROM waiting w
        WHERE blocked IS NULL AND NOT EXISTS (SELECT FROM busy WHERE storage_id=w.storage_id)
        ORDER BY storage_id,created_at,id
    )
    SELECT q.id,q.blocked, (SELECT count(*) FROM busy WHERE storage_id=q.storage_id) +
        (SELECT count(*) FROM waiting w WHERE w.blocked IS NULL AND w.storage_id=q.storage_id AND (w.created_at,w.id)<(q.created_at,q.id)) +
        (SELECT count(*) FROM ready r WHERE r.storage_id<>q.storage_id AND (r.created_at,r.id)<(q.created_at,q.id)) AS ahead
    FROM waiting q WHERE q.id=ANY(%s::uuid[])""", (queued,))} if queued else {}

    for run in runs:
        status = run["status"]
        active = status in ("queued", "running")
        end = run["observed_at"] if active else run["finished_at"]
        run["elapsed_seconds"] = max(0, int((end - run["created_at"]).total_seconds())) if end else None
        phase, reason = status, None
        position = positions.get(run["id"], {})
        if status == "queued":
            reason = position.get("blocked") or ("workspace_busy" if run["workspace_busy"] else queue_reason)
        elif active and run["cancel_requested"]:
            phase = "stopping"
        elif run["live_ui"] or run.get("approvals") or (status == "succeeded" and not run["answered"] and (run["interaction"] or {}).get("question")):
            phase, reason = "waiting_question", "response_requested"
        elif status == "running":
            if run["finalizing_at"] or run["result_staged"]:
                phase = "finalizing"
            elif run["execution_started_at"] or run["live_ready"] or run["events"]:
                phase = "executing"
            else:
                phase = "preparing"
                if not run["worker_started_at"]:
                    reason = "awaiting_worker"
        elif status == "succeeded":
            phase = "complete"
        run.update(phase=phase, wait_reason=reason, ahead=0 if position.get("blocked") else position.get("ahead", 0))


def conversation(sid):
    with db() as c:
        session = c.execute("SELECT a.id,a.title,a.storage_id,a.tool_settings,a.parent_session_id,a.branched_from_run_id,a.expires_at,a.shared_at,a.expires_at<now()+interval '7 days' AS expiring,s.name,a.transcript IS NOT NULL AS has_transcript,octet_length(a.transcript)>4000000 AS near_limit FROM authorized_session a JOIN personal_storage s ON s.id=a.storage_id WHERE a.id=%s AND a.owner_id=%s AND expires_at>now()", (sid,g.owner)).fetchone()
        if not session:
            abort(404)
        direction=next((key for key in ("before","after","around") if key in request.args),None)
        params=[sid]
        boundary=""
        if request.args.getlist("active"):
            ids=request.args.getlist("active")
            if direction or len(ids)>60 or request.args.get("fragment")!="1": abort(400)
            try: params.append([UUID(value) for value in ids])
            except ValueError: abort(400)
            boundary=" AND r.id=ANY(%s)"
        if direction:
            try: cursor=UUID(request.args[direction])
            except ValueError: abort(400)
            order={"before":"<","after":">","around":"<="}[direction]
            boundary=f" AND (created_at,id) {order} (SELECT created_at,id FROM analysis_run WHERE session_id=%s AND id=%s)"
            params.extend((sid,cursor))
        ordering="ASC" if direction=="after" else "DESC"
        runs=c.execute(f"""SELECT id,storage_id,held_until,created_at,request_key,execution_mode,external_approved,approved_plan,prompt,answer,status,cancel_requested,failure_reason,report,interaction,inherited,input_manifest_captured,
            started_at,worker_started_at,execution_started_at,finalizing_at,finished_at,statement_timestamp() AS observed_at,
            pending_transcript IS NOT NULL AS result_staged,
            status='queued' AND EXISTS(SELECT FROM analysis_run busy WHERE busy.storage_id=r.storage_id AND busy.status='running') AS workspace_busy,
            EXISTS(SELECT FROM analysis_run reply WHERE reply.session_id=r.session_id AND reply.request_key=r.id) AS answered
            FROM analysis_run r WHERE session_id=%s {boundary}
            ORDER BY created_at {ordering},id {ordering} LIMIT %s""",[*params,60 if "active" in request.args else 21]).fetchall()
        more=len(runs)>20
        if "active" not in request.args: runs=runs[:20]
        if ordering=="DESC": runs.reverse()
        has_newer=False
        if direction=="around" and request.args.get("fragment")!="1":
            if not runs: abort(404)
            has_newer=bool(c.execute("""SELECT 1 FROM analysis_run WHERE session_id=%s
                AND (created_at,id)>(%s,%s) LIMIT 1""",(sid,runs[-1]["created_at"],cursor)).fetchone())
        if request.args.get("fragment")!="1":
            labels,defaults=catalog.available(c,g.owner,session["storage_id"])
            session.update(branches.lineage(c,session,g.owner))
            session["agent_tasks"]=c.execute("""SELECT t.state,coalesce(n.label,t.connection_id) AS label FROM agent_task t
                LEFT JOIN runtime_connection n ON n.id=t.connection_id WHERE t.session_id=%s AND t.task_id IS NOT NULL
                ORDER BY 2""",(sid,)).fetchall()
            session["logins"]=mcp_oauth.needing_login(c,g.owner,session["tool_settings"])
            draft=None
            if request.args.get("draft"):
                try: draft_run=UUID(request.args["draft"])
                except ValueError: abort(400)
                # Only a prompt from the user's own current chats is copied into the composer.
                row=c.execute("""SELECT r.prompt FROM analysis_run r JOIN authorized_session a ON a.id=r.session_id
                    WHERE r.id=%s AND a.owner_id=%s AND a.expires_at>now()""",(draft_run,g.owner)).fetchone()
                draft=row["prompt"] if row else None
            notice=tr("This turn cannot be branched because its saved conversation history is incomplete.") \
                if request.args.get("notice")=="branch-unavailable" else None
            sessions=recent_sessions(c)
            stores=visible_stores(c)
        events_by_run={}
        previews_by_run={}
        if runs:
            run_ids=[run["id"] for run in runs]
            for row in c.execute("SELECT run_id,path,kind,revision FROM run_preview WHERE run_id=ANY(%s::uuid[]) ORDER BY run_id,path",(run_ids,)):
                previews_by_run.setdefault(row["run_id"],[]).append(row)
            for event in c.execute("SELECT run_id,kind,body FROM chat_event WHERE run_id=ANY(%s::uuid[]) ORDER BY run_id,id",
                                   (run_ids,)):
                events_by_run.setdefault(event["run_id"],[]).append(event)
        run_modes.annotate(c,sid,runs)
        run_rpc.add_turn_state(c,runs)
        mcp_tools.add_pending(c,runs)
        run_files.add_turn_outputs(c,runs,session["storage_id"])
        memory.saved_suggestions(c,runs,g.owner)
        user_skills.compare_drafts(c,runs,g.owner)
        for run in runs:
            run["can_branch"]=session["has_transcript"] and run["status"]=="succeeded"
            run["previews"]=preview_items(run,previews_by_run.get(run["id"],[]))
            run["events"]=[]
            for kind,group in groupby(events_by_run.get(run["id"],[]),key=lambda event:event["kind"]):
                if kind in ("status","environment","activity","tool","output","tool_error"):
                    run["events"].extend(group)
                else:
                    separator="" if kind=="text" else "\n"
                    run["events"].append({"kind":kind,"body":separator.join(event["body"] for event in group)})
        add_run_lifecycle(c,runs)
        if request.args.get("fragment")!="1":
            current=accessible_storage(c,session["storage_id"],analysis=True,read_lock=True)
            record_workspace_access(c,current)
    if request.args.get("fragment")=="1":
        return render_template("turns.html",runs=runs,session=session),200,{"X-More-Turns":str(int(more))}
    return render_template("session.html", session=session, more=more, has_newer=has_newer, current=current, stores=stores, sessions=sessions, runs=runs, key=uuid4(), catalog=labels,defaults=defaults,default_model=defaults["model"],draft=draft,notice=notice)


def shared_conversation(sid):
    """A read-only view of a chat its owner shared with the workspace."""
    with db() as c:
        session=c.execute("""SELECT a.id,a.title,a.owner_id,a.storage_id,a.shared_at,a.transcript IS NOT NULL AS has_transcript,s.name
            FROM authorized_session a JOIN personal_storage s ON s.id=a.storage_id
            WHERE a.id=%s AND a.expires_at>now() AND """+READABLE_SESSION,(sid,*readable_params())).fetchone()
        if not session: abort(404)
        if session["owner_id"]==g.owner: return redirect(url_for("conversation",sid=sid))
        store=accessible_storage(c,session["storage_id"],read_lock=True)
        around=request.args.get("around",type=UUID)
        if "around" in request.args and not around: abort(400)
        runs=c.execute("""SELECT id,storage_id,held_until,created_at,request_key,execution_mode,external_approved,approved_plan,prompt,answer,status,cancel_requested,failure_reason,report,interaction,inherited,input_manifest_captured,
            started_at,worker_started_at,execution_started_at,finalizing_at,finished_at,statement_timestamp() AS observed_at,
            pending_transcript IS NOT NULL AS result_staged,
            status='queued' AND EXISTS(SELECT FROM analysis_run busy WHERE busy.storage_id=r.storage_id AND busy.status='running') AS workspace_busy,
            EXISTS(SELECT FROM analysis_run reply WHERE reply.session_id=r.session_id AND reply.request_key=r.id) AS answered
            FROM analysis_run r WHERE session_id=%s AND (%s::uuid IS NULL OR (created_at,id)<=(
                SELECT created_at,id FROM analysis_run WHERE session_id=%s AND id=%s))
            ORDER BY created_at DESC,id DESC LIMIT 101""",(sid,around,sid,around)).fetchall()
        more=len(runs)>100
        if around and not runs: abort(404)
        earlier=runs[100]["id"] if more else None
        runs=runs[:100][::-1]
        previews_by_run,events_by_run={},{}
        if runs:
            run_ids=[run["id"] for run in runs]
            for row in c.execute("SELECT run_id,path,kind,revision FROM run_preview WHERE run_id=ANY(%s::uuid[]) ORDER BY run_id,path",(run_ids,)):
                previews_by_run.setdefault(row["run_id"],[]).append(row)
            for event in c.execute("SELECT run_id,kind,body FROM chat_event WHERE run_id=ANY(%s::uuid[]) ORDER BY run_id,id",(run_ids,)):
                events_by_run.setdefault(event["run_id"],[]).append(event)
        run_rpc.add_turn_state(c,runs)
        run_files.add_turn_outputs(c,runs,session["storage_id"])
        can_branch=store["role"] in EDITORS and session["has_transcript"]
        for run in runs:
            run["can_branch"]=can_branch and run["status"]=="succeeded"
            run["previews"]=preview_items(run,previews_by_run.get(run["id"],[]))
            run["events"]=[]
            for kind,group in groupby(events_by_run.get(run["id"],[]),key=lambda event:event["kind"]):
                if kind in ("status","environment","activity","tool","output","tool_error"):
                    run["events"].extend(group)
                else:
                    separator="" if kind=="text" else "\n"
                    run["events"].append({"kind":kind,"body":separator.join(event["body"] for event in group)})
        add_run_lifecycle(c,runs)
        record_workspace_access(c,store)
    notice=tr("This turn cannot be branched because its saved conversation history is incomplete.") \
        if request.args.get("notice")=="branch-unavailable" else None
    return render_template("shared_session.html",session=session,current=store,runs=runs,earlier=earlier,around=around,readonly=True,notice=notice)


def session_settings(sid):
    with db() as c:
        session = c.execute("SELECT storage_id FROM authorized_session WHERE id=%s AND owner_id=%s AND expires_at>now()", (sid,g.owner)).fetchone()
        if not session: abort(404)
        settings=selected_tools(c, session["storage_id"])
        if not c.execute("UPDATE authorized_session SET tool_settings=%s WHERE id=%s AND owner_id=%s AND expires_at>now() RETURNING id",
                         (Jsonb(settings),sid,g.owner)).fetchone(): abort(404)
    return redirect(url_for("conversation",sid=sid))


def submit(sid):
    try:
        with db() as c:
            key=UUID(request.form["key"])
            if "reasoning_effort" in request.form:
                session=c.execute("SELECT storage_id FROM authorized_session WHERE id=%s AND owner_id=%s AND expires_at>now() FOR UPDATE",(sid,g.owner)).fetchone()
                if not session: abort(404)
                settings=selected_tools(c, session["storage_id"])
                repeated=c.execute("SELECT 1 FROM analysis_run WHERE session_id=%s AND request_key=%s",(sid,key)).fetchone()
                if not repeated:
                    c.execute("UPDATE analysis_session SET tool_settings=%s WHERE id=%s",(Jsonb(settings),sid))
            prompt = chat_prompt(c,sid)
            set_submission_language(c,sid,key)
            submit_analysis(c,sid,key,prompt)
    except ValueError:
        abort(400)
    except psycopg.errors.RaiseException as exc:
        abort(409 if exc.diag.message_primary == "request key conflict" else 404)
    return redirect(url_for("conversation", sid=sid))


def answer_question(sid,rid):
    with db() as c:
        row=c.execute("""SELECT r.interaction,r.execution_mode FROM analysis_run r JOIN authorized_session a ON r.session_id=a.id
            WHERE a.id=%s AND a.owner_id=%s AND a.expires_at>now() AND r.id=%s AND r.status='succeeded'
            FOR UPDATE OF a""",(sid,g.owner,rid)).fetchone()
        if not row or not (row["interaction"] or {}).get("question"): abort(404)
        choice=request.form.get("choice","")
        note=request.form.get("note","").strip()
        if (choice and choice not in row["interaction"]["options"]) or len(note)>8000 or not (choice or note): abort(400)
        prompt=row["interaction"]["question"]+"\n"+"\n".join(filter(None,(choice,note)))
        try:
            run_modes.select_mode(c,row["execution_mode"])
            set_submission_language(c,sid,rid)
            submit_analysis(c,sid,rid,prompt)
        except psycopg.errors.RaiseException: abort(409)
    return redirect(url_for("conversation",sid=sid))


def chat_image(rid,index):
    with db() as c:
        row=c.execute("""SELECT r.storage_id,r.interaction FROM analysis_run r JOIN authorized_session a ON r.session_id=a.id
            JOIN personal_storage s ON s.id=a.storage_id
            WHERE r.id=%s AND """+READABLE_SESSION+""" AND a.expires_at>now() AND r.status='succeeded'
            FOR KEY SHARE OF s""",(rid,*readable_params())).fetchone()
        images=(row["interaction"] or {}).get("images",[]) if row else []
        if index>=len(images): abort(404)
        return file_response(blobs.open_blob(row["storage_id"],images[index]["blob"]),image=True)


def init_app(app):
    run_modes.init_app(app)
    mcp_tools.init_app(app)
    mcp_oauth.init_app(app)
    app.post("/sessions")(create_session)
    app.get("/sessions/<uuid:sid>")(conversation)
    app.get("/sessions/<uuid:sid>/shared")(shared_conversation)
    app.post("/sessions/<uuid:sid>/settings")(session_settings)
    app.post("/sessions/<uuid:sid>")(submit)
    app.post("/sessions/<uuid:sid>/answer/<uuid:rid>")(answer_question)
    app.get("/runs/<uuid:rid>/images/<int:index>")(chat_image)

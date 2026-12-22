from . import change_sets, git_http, library, mcp_oauth, mcp_tools, run_modes, skill_files
from .i18n import tr, set_language
from . import blobs, catalog, answer_preview, connections, mcp_http, mcp_sse, memory, run_rpc, user_skills, run_files
from .model_usage import StreamUsage
from .system_settings import current_settings
from .files_routes import file_response, open_manifest_file, open_workspace_file, raster, valid_path
from .db import db, token
from .file_limits import FILE_LIMIT
from .runtime_registries import supports_policy
from .report_schema import parse_report_json, valid_report
from uuid import uuid4
from psycopg.types.json import Jsonb
from flask import abort, jsonify, request
import base64
import mimetypes
import re
import hmac
import psycopg
from flask import current_app as app


from functools import wraps


def worker_credential(handler):
    """Validate the per-job credential before reading the request body."""
    @wraps(handler)
    def checked(**kwargs):
        subject = kwargs["rid"] if "rid" in kwargs else "probe-" + str(kwargs["pid"])
        if not hmac.compare_digest(request.headers.get("Authorization", ""), "Bearer " + token(subject)):
            abort(403)
        if handler.__name__ in ("ask_agent","remote_mcp","mcp_permission"):
            with db() as c:
                run = active_run(c, kwargs["rid"])
                if run["execution_mode"]!="agent" and not run["external_approved"]:
                    abort(403)
        return handler(**kwargs)
    return checked


@worker_credential
def probe_config(pid):
    with db() as c:
        row=c.execute("""SELECT config FROM connection_probe WHERE id=%s AND kind='servers'
            AND status IN ('queued','running') AND expires_at>now()""",(pid,)).fetchone()
        if not row: abort(404)
    config=dict(row["config"]["config"])
    if row["config"].get("token"): config["env"]={"MCP_TOKEN":connections.credential(row["config"])}
    return jsonify(config)


@worker_credential
def probe_tools(pid):
    tools=mcp_tools.describe(run_rpc.json_object().get("tools"))
    with db() as c:
        if not c.execute("""UPDATE connection_probe SET tools=%s WHERE id=%s AND kind='servers'
            AND status IN ('queued','running') AND expires_at>now() RETURNING id""",(Jsonb(tools),pid)).fetchone(): abort(404)
    return "",204


@worker_credential
def mcp_permission(rid):
    body=run_rpc.json_object()
    with db() as c:
        settings=active_run(c,rid,lock=True)["tool_settings"]
        server=body.get("server")
        if server not in settings.get("servers",[]): abort(403)
        remote=bool(catalog.entry(settings,catalog.servers,server)["config"].get("url"))
        return jsonify(mcp_tools.ask(c,rid,server,body,remote))


@worker_credential
def skill_bundle(rid,digest):
    with db() as c:
        skills=active_run(c,rid)["tool_settings"].get("skill_snapshot",[])
        if not any(skill.get("bundle")==digest for skill in skills): abort(404)
        return jsonify(files=skill_files.contents(c,digest))


@worker_credential
def stage_preview(rid):
    path=valid_path(request.args["path"])
    with db() as c:
        if active_run(c,rid,lock=True)["execution_mode"]=="plan":
            abort(403)
        data=request.get_data()
        kind=None
        if request.method=="PUT":
            if path=="report.json" and len(data)<=500000:
                try:
                    if valid_report(parse_report_json(data)): kind="report"
                except (UnicodeError, ValueError, RecursionError): pass
            elif path.lower().endswith((".html",".htm")) and len(data)<=500000:
                try:
                    if data.decode("utf-8").strip(): kind="html"
                except UnicodeError: pass
            elif path.lower().endswith((".md",".markdown")) and len(data)<=128000:
                try:
                    if data.decode("utf-8").strip(): kind="markdown"
                except UnicodeError: pass
            elif len(data)<=2*1024*1024 and raster(data): kind="image"
        if kind:
            c.execute("""INSERT INTO run_preview(run_id,path,kind,body) VALUES (%s,%s,%s,%s)
                ON CONFLICT(run_id,path) DO UPDATE SET body=excluded.body,kind=excluded.kind,revision=gen_random_uuid()""",(rid,path,kind,data))
        else:
            c.execute("DELETE FROM run_preview WHERE run_id=%s AND path=%s",(rid,path))
    return "",204


def active_run(c, rid, *, lock=False, rpc=False, event=False):
    row_lock = " FOR NO KEY UPDATE OF r" if lock else ""
    if rpc:
        fields = """r.pending_transcript IS NOT NULL AS result_staged,
            r.tool_settings->'packages' AS packages,r.tool_settings->>'language' AS language"""
    elif event:
        fields = "r.first_text_at,r.tool_settings->>'language' AS language"
    else:
        fields = """coalesce((r.runtime_profile_snapshot->>'model_call_limit')::int,40) AS call_limit,
            r.execution_mode,r.external_approved,r.prompt,r.tool_settings,a.transcript,a.storage_id,a.dataset_id,a.id AS sid,
            jsonb_build_object('name',r.runtime_profile_snapshot->'name',
                'pip_policy',r.runtime_profile_snapshot->'pip_policy',
                'npm_policy',r.runtime_profile_snapshot->'npm_policy',
                'cpu',r.runtime_profile_snapshot->'cpu_millis',
                'memory',r.runtime_profile_snapshot->'memory_mib',
                'temporary',r.runtime_profile_snapshot->'temporary_mib',
                'timeout',r.runtime_profile_snapshot->'timeout_seconds') AS profile_info"""
    row = c.execute(f"""SELECT {fields}
        FROM analysis_run r JOIN authorized_session a ON a.id=r.session_id
        WHERE r.id=%s AND status='running' AND NOT r.access_revoked AND NOT r.cancel_requested
          AND a.expires_at>clock_timestamp()""" + row_lock, (rid,)).fetchone()
    if not row:
        abort(404)
    set_language((row["language"] if (rpc or event) else row["tool_settings"].get("language")) or "en")
    return row


@worker_credential
def job_input(rid):
    with db() as c:
        row=active_run(c,rid,lock=True)
        if not supports_policy(row["profile_info"], request.headers):
            abort(409, description="Update the worker image to support package policies.")
        c.execute("""UPDATE analysis_run SET worker_started_at=clock_timestamp(),startup_reason=NULL
            WHERE id=%s AND worker_started_at IS NULL""",(rid,))
        settings=row.pop("tool_settings")
        row["runtime"]=catalog.worker_settings(settings, c)
        if row["execution_mode"]=="plan":
            row["files"]=c.execute("""SELECT path FROM workspace_file WHERE storage_id=%s
                ORDER BY path LIMIT 80""",(row["storage_id"],)).fetchall()
        else:
            row["files"]=run_files.capture_inputs(c,rid,row["storage_id"],row["dataset_id"],row["runtime"]["model"],settings.get("reasoning_effort"),task=row)
        row["held_changes"]=change_sets.previous_turn_note(c,row["sid"],rid)
        row["agent_tasks"]=c.execute("""SELECT connection_id AS agent,state FROM agent_task WHERE session_id=%s
            AND task_id IS NOT NULL AND connection_id=ANY(%s)""",(row["sid"],settings.get("agents",[]))).fetchall()
        row["resume"]=run_modes.resume_state(c,rid)
        elapsed=c.execute("SELECT extract(epoch FROM clock_timestamp()-started_at)::int AS seconds FROM analysis_run WHERE id=%s",(rid,)).fetchone()["seconds"]
        allowed=(row["profile_info"] or {}).get("timeout") or current_settings(c)["analysis_timeout_seconds"]
        row["seconds_left"]=allowed-(elapsed or 0)
        row["workspace_changes"]=run_files.changes_since_previous_turn(c,rid,row["sid"])
        row["memory"]=memory.for_run(c,row["sid"])
        if row["execution_mode"]!="plan":
            row["git"]=git_http.describe(c,row["storage_id"])
        row["instructions"]=library.instructions(c,row["sid"])
        row["folders"]=[r["path"] for r in c.execute("SELECT path FROM workspace_folder WHERE storage_id=%s",(row["storage_id"],))]
        if row["dataset_id"] and row["execution_mode"]!="plan":
            row["legacy_path"]=c.execute("SELECT csv_text FROM dataset WHERE id=%s",(row["dataset_id"],)).fetchone()["csv_text"]
        return jsonify(row)


@worker_credential
def worker_phase(rid):
    with db() as c:
        active_run(c,rid,lock=True)
        phase = run_rpc.json_object().get("phase")
        if phase == "executing":
            c.execute("""UPDATE analysis_run SET execution_started_at=clock_timestamp()
                WHERE id=%s AND execution_started_at IS NULL AND finalizing_at IS NULL""",(rid,))
        elif phase == "finalizing":
            c.execute("""UPDATE analysis_run SET finalizing_at=clock_timestamp()
                WHERE id=%s AND finalizing_at IS NULL""",(rid,))
        else:
            abort(400)
    return "",204


@worker_credential
def worker_rpc_commands(rid):
    with db() as c:
        row = active_run(c,rid,lock=True,rpc=True)
        if row["result_staged"]: abort(409)
        run_rpc.start(c,rid,row["packages"] or [],run_rpc.json_object())
    return "",204


@worker_credential
def worker_rpc_input(rid):
    with db() as c:
        active_run(c,rid,lock=True,rpc=True)
        if request.method == "GET":
            return jsonify(inputs=run_rpc.pending(c,rid))
        run_rpc.acknowledge(c,rid,run_rpc.json_object())
    return "",204


@worker_credential
def worker_rpc_settle(rid):
    with db() as c:
        active_run(c,rid,lock=True,rpc=True)
        return jsonify(closed=run_rpc.settle(c,rid))


@worker_credential
def worker_rpc_dialog(rid):
    with db() as c:
        active_run(c,rid,lock=True,rpc=True)
        run_rpc.post_dialog(c,rid,run_rpc.json_object())
    return "",204


@worker_credential
def worker_rpc_close_dialog(rid):
    with db() as c:
        active_run(c,rid,lock=True,rpc=True)
        run_rpc.close_dialog(c,rid,run_rpc.dialog_id(run_rpc.json_object().get("id")))
    return "",204


@worker_credential
def worker_file(rid):
    path=valid_path(request.args["path"])
    with db() as c:
        run=active_run(c,rid)
        storage=run["storage_id"]
        if run["execution_mode"]=="plan":
            abort(403)
        if request.method=="GET":
            if not c.execute("SELECT id FROM personal_storage WHERE id=%s FOR KEY SHARE",(storage,)).fetchone(): abort(404)
            state=c.execute("SELECT input_manifest_captured FROM analysis_run WHERE id=%s",(rid,)).fetchone()
            if not state: abort(404)
            if state["input_manifest_captured"]:
                row=c.execute("""SELECT f.blob,f.size_bytes,d.csv_text FROM run_input_file f LEFT JOIN dataset d ON d.id=f.legacy_id
                    WHERE f.run_id=%s AND f.path=%s AND NOT f.virtual""",(rid,path)).fetchone()
                if row and "Range" in request.headers:
                    interval = re.fullmatch(r"bytes=([0-9]{1,10})-([0-9]{1,10})", request.headers["Range"])
                    if not interval or not row["blob"]:
                        abort(416)
                    start, stop = map(int, interval.groups())
                    total = row["size_bytes"]
                    if not 0 <= start <= stop < total:
                        abort(416)
                    response = file_response(blobs.open_slice(storage,row["blob"],start,stop,total))
                    response.status_code = 206
                    response.headers["Content-Range"] = f"bytes {start}-{stop}/{total}"
                    return response
                return file_response(open_manifest_file(storage,row))
            return file_response(open_workspace_file(c,storage,path))
        # A slow staging write can outlive the running status observed above.
        # Hold the same storage lock used for cleanup until its manifest commits.
        c.execute("SELECT id FROM personal_storage WHERE id=%s FOR SHARE",(storage,))
        active_run(c,rid)
        size=0
        blob=None
        if request.method=="PUT":
            blob=uuid4()
            request.max_content_length=FILE_LIMIT
            size=request.content_length
            if size is None: abort(411)
            if size>FILE_LIMIT: abort(413)
            from werkzeug.wsgi import LimitedStream
            blobs.put(storage,blob,LimitedStream(request.stream,size))
        active_run(c,rid,lock=True)
        if blob is not None:
            c.execute("INSERT INTO workspace_blob_name VALUES (%s,%s,%s)",(storage,blob,path))
        c.execute("""INSERT INTO workspace_change VALUES (%s,%s,%s,%s)
            ON CONFLICT(run_id,path) DO UPDATE SET blob=excluded.blob,size_bytes=excluded.size_bytes""",(rid,path,blob,size))
    return "",204


@worker_credential
def worker_event(rid):
    with db() as c:
        run = active_run(c,rid,lock=True,event=True)
        event=run_rpc.json_object()
        if event.get("kind") not in ("activity","environment","text","tool","output","tool_error","failure","status","text_reset") or not isinstance(event.get("body"),str): abort(400)
        if event["kind"]=="text_reset":
            if not re.fullmatch(r"[0-9]{1,9}",event["body"]): abort(400)
            c.execute("""DELETE FROM chat_event WHERE id IN (
                SELECT id FROM chat_event WHERE run_id=%s AND kind='text' ORDER BY id DESC LIMIT %s
            )""",(rid,int(event["body"])))
            return "",204
        if event["kind"]=="failure":
            c.execute("UPDATE analysis_run SET failure_reason=COALESCE(failure_reason,%s) WHERE id=%s",(event["body"][:512],rid))
            return "",204
        body = event["body"][:16000]
        if event["kind"]=="activity" and body.startswith("skill "):
            # Count one use per run, and only for a skill that the run received.
            c.execute("""INSERT INTO skill_use(run_id,name,release_id)
                SELECT x.id,s->>'name',r.id FROM analysis_run x
                CROSS JOIN jsonb_array_elements(x.tool_settings->'skill_snapshot') s
                LEFT JOIN skill_release r ON r.id::text=s->>'release'
                WHERE x.id=%s AND s->>'name'=%s ON CONFLICT DO NOTHING""",(rid,body[6:]))
        c.execute("INSERT INTO chat_event(run_id,kind,body) VALUES (%s,%s,%s)",(rid,event["kind"],body))
        if event["kind"] == "text" and run["first_text_at"] is None and body.strip():
            c.execute("UPDATE analysis_run SET first_text_at=clock_timestamp() WHERE id=%s",(rid,))
    return "",204


def connection_draft(value):
    """Only offer editable personal URL suggestions, never commands or credentials."""
    if not isinstance(value,dict) or set(value)!={"kind","label","transport","url"}:
        return None
    if not all(isinstance(v,str) and v.isprintable() for v in value.values()):
        return None
    methods={"servers":("http","sse"),"agents":("jsonrpc","stream")}
    url=value["url"]
    if (value["transport"] not in methods.get(value["kind"],())
            or not 1<=len(value["label"].strip())<=100 or len(url)>2048
            or "?" in url or " " in url or chr(92) in url):
        return None
    try:
        connections.origin(url)
    except ValueError:
        return None
    return {**value,"label":value["label"].strip()}


def interaction_metadata(c,rid,sid,value):
    meta={}
    if not isinstance(value,dict): return meta
    draft=connection_draft(value.get("connection_draft"))
    if draft: meta["connection_draft"]=draft
    question=value.get("question")
    options=value.get("options")
    if (isinstance(question,str) and 0<len(question.strip())<=1000 and isinstance(options,list)
        and 2<=len(options)<=8 and all(isinstance(o,str) and 0<len(o.strip())<=200 for o in options)
        and len(set(options))==len(options)):
        meta.update(question=question,options=options)
    images=value.get("images")
    if isinstance(images,list):
        meta["images"]=[]
        for path in images[:8]:
            if not isinstance(path,str) or len(path)>1024 or chr(0) in path: continue
            blob=c.execute("""SELECT blob FROM (SELECT blob,0 AS priority FROM workspace_change WHERE run_id=%s AND path=%s
                UNION ALL SELECT blob,1 FROM workspace_file WHERE storage_id=%s AND path=%s) refs ORDER BY priority LIMIT 1""",
                (rid,path,sid,path)).fetchone()
            if blob and blob["blob"]:
                stream,_=blobs.open_blob(sid,blob["blob"])
                try:
                    if raster(stream.read(12)): meta["images"].append({"path":path,"blob":str(blob["blob"])})
                finally: stream.close()
    return meta


@worker_credential
def result(rid):
    with db() as c:
        row = active_run(c,rid,lock=True)
        body = request.get_json()
        report = body.get("report")
        if report is not None and not valid_report(report):
            abort(400)
        if not all(isinstance(body.get(k),str) and body[k] for k in ("answer","transcript")):
            abort(400)
        if row["execution_mode"]=="plan":
            if report is not None or body.get("folders") or body.get("interaction"):
                abort(403)
        elif report is None and answer_preview.REQUEST.search(row["prompt"]) and len(body["answer"].encode())<=500000:
            report=answer_preview.answer_report(body["answer"],row["prompt"],valid_report)
            if not report and not c.execute("SELECT 1 FROM run_preview WHERE run_id=%s AND kind IN ('markdown','image','html')",(rid,)).fetchone():
                c.execute("""INSERT INTO run_preview(run_id,path,kind,body) VALUES (%s,%s,'markdown',%s)
                    ON CONFLICT DO NOTHING""",(rid,tr('Response report.md'),body["answer"].encode()))
        # Stage results; controller commits the checkpoint only after the Job succeeds.
        interaction=body.get("interaction")
        meta=interaction_metadata(c,rid,row["storage_id"],interaction)
        if isinstance(interaction,dict) and any(
            skill["name"]=="skill-creator" for skill in row["tool_settings"].get("skill_snapshot",[])
        ):
            draft=user_skills.validated_skill(interaction.get("skill_draft"))
            if draft: meta["skill_draft"]=draft
        suggestions=memory.validated_suggestions(interaction.get("memory_suggestions") if isinstance(interaction,dict) else None)
        if suggestions: meta["memory_suggestions"]=suggestions
        folders=body.get("folders")
        if folders is not None:
            if not isinstance(folders,list) or not all(isinstance(f,str) for f in folders): abort(400)
            folders=sorted({valid_path(f) for f in folders})
        c.execute("UPDATE analysis_run SET answer=%s,report=%s,interaction=%s,pending_folders=%s,pending_transcript=%s WHERE id=%s AND status='running' AND pending_transcript IS NULL", (body["answer"],Jsonb(report) if report else None,Jsonb(meta),Jsonb(folders) if folders is not None else None,body["transcript"],rid))
    return "",204


@worker_credential
def remote_mcp(rid,server):
    with db() as c:
        run=active_run(c,rid)
        settings=run["tool_settings"]
        if server not in settings.get("servers",[]): abort(403)
        peer=catalog.entry(settings,catalog.servers,server)
        if not peer["config"].get("url"): abort(404)
        owner=c.execute("SELECT owner_id FROM analysis_session WHERE id=%s",(run["sid"],)).fetchone()["owner_id"]
    ready=mcp_oauth.attach(peer,server,owner)
    if mcp_oauth.uses_oauth(peer) and not ready["access"]: abort(401)
    if peer["config"].get("type")=="sse": return mcp_sse.relay(ready,rid,server)
    renew=(lambda old: mcp_oauth.access_token(peer,server,owner,rejected=old)) if mcp_oauth.uses_oauth(peer) else None
    return mcp_http.relay(ready,rid,server,renew)


@worker_credential
def ask_agent(rid):
    def refused(message,status):
        return jsonify(message=message),status
    from . import a2a_client, project_team
    body=request.get_json()
    if not isinstance(body,dict): abort(400)
    target=body.get("agent")
    message=body.get("message")
    checking=body.get("check") is True
    history=project_team.role_history(body.get("history"))
    with db() as c:
        run=active_run(c,rid,lock=True)
        settings=run["tool_settings"]
        if not isinstance(target,str) or target not in settings.get("agents",[]):
            return refused(tr("This agent is not selected for the run."),403)
        if not checking and (not isinstance(message,str) or not 0<len(message.strip())<=16000): abort(400)
        role=settings.get("project_roles",{}).get(target)
        known=c.execute("SELECT * FROM agent_task WHERE session_id=%s AND connection_id=%s",(run["sid"],target)).fetchone() or {}
        waiting=known.get("state") in a2a_client.OPEN and known.get("task_id")
        if checking and not waiting: return refused(tr("This agent has no unfinished task in this chat."),409)
        # Waiting for a task that is already running costs no model call.
        if not waiting:
            budget=c.execute("UPDATE analysis_run SET model_calls=model_calls+1 WHERE id=%s AND model_calls<%s RETURNING model_calls",(rid,run["call_limit"])).fetchone()
            if not budget: return refused(tr('The model call limit ({limit}) was reached. Continue the run or split your request.').format(limit=run["call_limit"]),429)
        try: selected,attachments=agent_files(c,rid,run,body.get("files"),names_only=bool(role)) if not waiting else ([],[])
        except ValueError as error: return refused(str(error),400)
        if role:
            call=project_team.prepare(c,rid,target,role,budget["model_calls"])
    if role:
        try: return jsonify(project_team.delegate(rid,budget["model_calls"],call,role,message,selected,history,
                                                  last=budget["model_calls"]>=run["call_limit"]-1))
        except a2a_client.AgentError as error: return jsonify(message=str(error),code=error.code),502
    peer=catalog.entry(settings,catalog.agents,target)
    try:
        if waiting: result=a2a_client.check(peer,known["task_id"])
        else:
            result=a2a_client.send(peer,message,context=known.get("context_id"),
                                   task=known.get("task_id") if known.get("state")=="input-required" else None,attachments=attachments)
    except a2a_client.AgentError as error:
        if error.code in ("rejected","unknown-task"):
            # The remote conversation ended. Start a new one next time.
            with db() as c: c.execute("DELETE FROM agent_task WHERE session_id=%s AND connection_id=%s",(run["sid"],target))
        return jsonify(message=str(error),code=error.code),502
    state=result["state"]
    task=result.pop("task",None)
    if state not in (*a2a_client.OPEN,"input-required"): task=None
    context=result.pop("context",None) or known.get("context_id")
    with db() as c:
        c.execute("""INSERT INTO agent_task(session_id,connection_id,context_id,task_id,state) VALUES (%s,%s,%s,%s,%s)
            ON CONFLICT(session_id,connection_id) DO UPDATE SET context_id=excluded.context_id,task_id=excluded.task_id,
                state=excluded.state,updated_at=clock_timestamp()""",(run["sid"],target,context,task,state if task else None))
    if not result.get("files"): result.pop("files",None)
    if waiting and not checking and state not in a2a_client.OPEN: result["note"]="This is the result of the earlier task. The new message was not sent."
    if attachments: result["sent_files"]=selected
    return jsonify({**result,"label":peer.get("label",target),"pending":bool(task) and state in a2a_client.OPEN})


def agent_files(c,rid,run,wanted,names_only=False):
    """Only files that the user mentioned with @ in this run may leave the workspace."""
    if not wanted: return [],[]
    texts=[run["prompt"],*(row["text"] for row in c.execute("SELECT text FROM run_rpc_input WHERE run_id=%s AND text IS NOT NULL",(rid,)))]
    allowed=set().union(*(run_files.mentioned(text) for text in texts))
    # A mentioned folder includes its files.
    rows={row["path"]:row for row in c.execute("SELECT path,blob,size_bytes FROM run_input_file WHERE run_id=%s AND blob IS NOT NULL",(rid,))
          if allowed & {"/".join(row["path"].split("/")[:n]) for n in range(1,row["path"].count("/")+2)}}
    if wanted=="mentioned": wanted=sorted(rows)
    if not isinstance(wanted,list) or any(not isinstance(path,str) for path in wanted): abort(400)
    for path in wanted:
        if path not in rows: raise ValueError(tr("Agents can only receive files that the user mentioned with @: {path}").format(path=path[:200]))
    if names_only: return wanted,[]
    if len(wanted)>10 or sum(rows[path]["size_bytes"] for path in wanted)>5*1024*1024:
        raise ValueError(tr("Send at most 10 files and 5 MiB to an agent."))
    result=[]
    for path in wanted:
        source,_=blobs.open_blob(run["storage_id"],rows[path]["blob"])
        with source:
            result.append((path.rsplit("/",1)[-1],mimetypes.guess_type(path)[0] or "application/octet-stream",base64.b64encode(source.read()).decode()))
    return wanted,result


def wrap_up(body, remaining):
    """Ask for the final answer while calls remain, so finished work is not lost at the limit."""
    if remaining > 2 or not body.get("tools") or not isinstance(body.get("messages"), list):
        return
    body["messages"] = [*body["messages"], {"role": "user", "content":
        f"[Run notice] {remaining} model calls remain after this one. "
        + ("Finish writing the essential files now, then answer." if remaining else
           "Do not call tools. Give your final answer now and state clearly what is unfinished.")}]
    if not remaining:
        body["tool_choice"] = "none"


@worker_credential
def completions(rid):
    import requests
    from flask import Response, stream_with_context
    with db() as c:
        run=active_run(c,rid,lock=True)
        settings=run["tool_settings"]
        selected=catalog.model(settings)
        budget = c.execute("UPDATE analysis_run SET model_calls=model_calls+1 WHERE id=%s AND model_calls<%s RETURNING model_calls", (rid,run["call_limit"])).fetchone()
        if not budget:
            c.execute("UPDATE analysis_run SET failure_reason=%s WHERE id=%s",(tr('The model call limit ({limit}) was reached. Continue the run or split your request.').format(limit=run["call_limit"]),rid))
            return jsonify(error={"message":"Run model call budget exhausted."}),400
        number = budget["model_calls"]
        c.execute("""INSERT INTO model_call_usage(run_id,call_number,model_connection,model_id)
                     VALUES (%s,%s,%s,%s)""",(rid,number,settings.get("model") or "default",selected[0]))
        c.execute("UPDATE analysis_run SET failure_reason=NULL WHERE id=%s",(rid,))
    body = request.get_json()
    body["model"] = selected[0]
    wrap_up(body, run["call_limit"] - number)
    if settings.get("reasoning_effort"):
        body["reasoning_effort"]=settings["reasoning_effort"]
    endpoint=settings.get("connections",{}).get(settings.get("model"),{})
    headers={"Authorization":"Bearer "+selected[2]} if selected[2] else {}
    usage = StreamUsage()
    proxy_status = 502
    proxy_message = "Model gateway unavailable."
    try: upstream=connections.post(endpoint,selected[1],headers=headers,json=body,stream=True,timeout=(10,180))
    except (requests.RequestException,OSError):
        reason=tr('Unable to connect to the model server. Check the endpoint and network.')
    else:
        reason=None
        if not 200 <= upstream.status_code < 300:
            code=upstream.status_code
            proxy_status = code if 400 <= code < 600 else 502
            proxy_message = f"Model server HTTP {proxy_status}."
            try:
                if code in (400, 413, 422):
                    # Classify the response for pi without forwarding private provider data.
                    sample = next(upstream.iter_content(chunk_size=8192), b"").lower()
                    if code == 413 or any(marker in sample for marker in (
                        b"context_length_exceeded", b"maximum context length", b"context window exceeded",
                        b"exceeds the context window", b"prompt is too long", b"prompt too long",
                        b"exceeds the available context size", b"too many tokens",
                    )):
                        proxy_message = "Input exceeds the context window."
            except (requests.RequestException, OSError):
                pass
            finally:
                upstream.close()
            hint={401:tr('Check the credentials.'),403:tr('Check model access permissions.'),429:tr('Check the request limit or remaining usage.'),
                  400:tr('Check the model input format and context limit.')}
            reason=tr("The model server returned HTTP {code}. ").format(code=code)+hint.get(code,tr('Check the model connection.'))
    if reason:
        with db() as c: c.execute("UPDATE analysis_run SET failure_reason=%s WHERE id=%s AND status='running' AND NOT cancel_requested",(reason,rid))
        return jsonify(error={"message":proxy_message}),proxy_status
    def chunks():
        try:
            is_stream = "text/event-stream" in upstream.headers.get("Content-Type","").lower()
            for chunk in upstream.iter_content(chunk_size=1024):
                if is_stream:
                    usage.feed(chunk)
                else:
                    usage.feed_json(chunk)
                yield chunk
        finally:
            upstream.close()
            try:
                usage.finish()
                with db() as c:
                    c.execute("""UPDATE model_call_usage SET first_output_ms=%s,prompt_tokens=%s,cached_tokens=%s,output_tokens=%s
                                 WHERE run_id=%s AND call_number=%s""",
                              (usage.first_output_ms,usage.prompt_tokens,usage.cached_tokens,usage.output_tokens,rid,number))
            except psycopg.Error:
                app.logger.exception("Could not save model usage for run %s call %s",rid,number)
    return Response(stream_with_context(chunks()),content_type=upstream.headers.get("Content-Type","application/json"))


def init_app(app):
    git_http.init_app(app)
    app.get("/internal/<uuid:pid>/probe")(probe_config)
    app.post("/internal/<uuid:pid>/probe")(probe_tools)
    app.post("/internal/<uuid:rid>/mcp-permission")(mcp_permission)
    app.get("/internal/<uuid:rid>/skill-files/<digest>")(skill_bundle)
    app.route("/internal/<uuid:rid>/preview",methods=["PUT","DELETE"])(stage_preview)
    app.get("/internal/<uuid:rid>/input")(job_input)
    app.post("/internal/<uuid:rid>/phase")(worker_phase)
    app.post("/internal/<uuid:rid>/rpc/commands")(worker_rpc_commands)
    app.route("/internal/<uuid:rid>/rpc/input",methods=["GET","POST"])(worker_rpc_input)
    app.post("/internal/<uuid:rid>/rpc/input/settle")(worker_rpc_settle)
    app.post("/internal/<uuid:rid>/rpc/ui")(worker_rpc_dialog)
    app.post("/internal/<uuid:rid>/rpc/ui/close")(worker_rpc_close_dialog)
    app.route("/internal/<uuid:rid>/file",methods=["GET","PUT","DELETE"])(worker_file)
    app.post("/internal/<uuid:rid>/event")(worker_event)
    app.post("/internal/<uuid:rid>/result")(result)
    app.route("/internal/<uuid:rid>/mcp/<server>",methods=["GET","POST","DELETE"])(remote_mcp)
    app.post("/internal/<uuid:rid>/a2a")(ask_agent)
    app.post("/internal/<uuid:rid>/v1/chat/completions")(completions)

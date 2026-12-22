from .i18n import tr
from .authorization import permits, visible_stores
from . import a2a_client, catalog, connections, mcp_http, mcp_oauth, mcp_sse, mcp_tools, skill_files, skill_library, user_skills, operations
from .db import db
from uuid import UUID
from psycopg.types.json import Jsonb
from flask import abort, g, jsonify, redirect, render_template, request, url_for
from werkzeug.exceptions import BadRequest
from .worker_routes import connection_draft


def connection_owner(scope):
    if scope not in ("personal","shared"): abort(404)
    if scope=="shared" and not g.is_admin: abort(403)
    return g.owner if scope=="personal" else None


def connection_row(c,key,owner):
    row=c.execute("SELECT * FROM runtime_connection WHERE id=%s AND owner_id IS NOT DISTINCT FROM %s",(key,owner)).fetchone()
    if not row: abort(404)
    return row


def test_connection(scope):
    owner=connection_owner(scope)
    with db() as c:
        old=connection_row(c,request.form["id"],owner) if request.form.get("id") else None
        kind=old["kind"] if old else request.form.get("kind")
        if kind not in ("models","servers","agents"): abort(400)
        try:
            config=connections.form_config(request.form,kind,owner is not None,old["config"] if old else {},connection=c)
        except BadRequest as error:
            return jsonify(message=error.description),400
    tools=None
    queued=kind=="servers" and not config["config"].get("url")
    if not queued:
        if kind=="servers" and mcp_oauth.uses_oauth(config):
            try: mcp_oauth.discover({**config,"personal":owner is not None})
            except mcp_oauth.LoginError as error: ok,message=False,str(error)
            else: ok,message=True,""
        elif kind=="servers":
            transport=mcp_sse if config["config"]["type"]=="sse" else mcp_http
            ok,message,tools=transport.probe(config,owner is not None)
        else: ok,message=connections.test_http(kind,config,owner is not None)
        if not ok:
            operations.record_failed_probe(db, kind)
            return jsonify(message=message),422
    with db() as c:
        if queued:
            c.execute("SELECT pg_advisory_xact_lock(hashtext(%s))",(g.owner,))
            if c.execute("SELECT 1 FROM connection_probe WHERE actor=%s AND status IN ('queued','running') AND expires_at>now()",(g.owner,)).fetchone():
                return jsonify(message=tr('An MCP test is already in progress.')),409
        row=c.execute("""INSERT INTO connection_probe(actor,scope,kind,config,status,tools) VALUES (%s,%s,%s,%s,%s,%s)
            RETURNING id,status,jsonb_array_length(tools) AS tools""",(g.owner,scope,kind,Jsonb(config),"queued" if queued else "passed",Jsonb(tools) if tools is not None else None)).fetchone()
    return jsonify(row)


def agent_card(scope):
    owner=connection_owner(scope)
    address=request.form.get("address","").strip()
    try:
        connections.origin(address)
        return jsonify(a2a_client.read_card({"personal":owner is not None},address))
    except ValueError: return jsonify(message=tr('Enter an HTTP or HTTPS endpoint without embedded credentials or a fragment.')),400
    except a2a_client.AgentError as error: return jsonify(message=str(error)),422


def probe_status(scope,pid):
    connection_owner(scope)
    with db() as c:
        row=c.execute("SELECT status,jsonb_array_length(tools) AS tools FROM connection_probe WHERE id=%s AND actor=%s AND scope=%s AND expires_at>now()",(pid,g.owner,scope)).fetchone()
        if not row: abort(404)
    return jsonify(row)


def suggested_chat(c,owner,run):
    return c.execute("""SELECT a.id,r.interaction->'connection_draft' AS draft
        FROM analysis_run r JOIN authorized_session a ON r.session_id=a.id
        WHERE r.id=%s AND a.owner_id=%s AND a.expires_at>now()
        AND r.status='succeeded' AND NOT r.inherited""",(run,owner)).fetchone()


def manage_connections(scope):
    owner=connection_owner(scope)
    group=request.args.get("group","")
    if group not in ("","models","agents","servers"): abort(404)
    with db() as c:
        if request.method=="POST":
            # Serialize simultaneous default changes, including the first default.
            c.execute("SELECT pg_advisory_xact_lock(51983419)")
            key=request.form.get("id")
            old=None
            if key:
                old=c.execute("SELECT * FROM runtime_connection WHERE id=%s AND owner_id IS NOT DISTINCT FROM %s FOR UPDATE",(key,owner)).fetchone()
                if not old: abort(404)
            if request.form.get("action")=="delete":
                if not old: abort(400)
                if old["kind"]=="models":
                    c.execute("UPDATE analysis_session SET tool_settings=tool_settings-'model' WHERE tool_settings->>'model'=%s",(key,))
                else:
                    group=old["kind"]
                    c.execute("""UPDATE analysis_session SET tool_settings=jsonb_set(tool_settings,ARRAY[%s],(tool_settings->%s)-%s)
                        WHERE (tool_settings->%s) ? %s""",(group,group,key,group,key))
                c.execute("DELETE FROM runtime_connection WHERE id=%s",(key,))
            else:
                kind=old["kind"] if old else request.form.get("kind")
                label=request.form.get("label","").strip()
                if kind not in ("models","agents","servers") or not 0<len(label)<=100: abort(400)
                config=connections.form_config(request.form,kind,owner is not None,old["config"] if old else {},connection=c)
                tools=None
                if not old or not connections.same_config(config,old["config"]) or request.form.get("proof"):
                    try: proof_id=UUID(request.form.get("proof",""))
                    except ValueError: abort(400,description=tr('First complete a connection test with the current settings.'))
                    proof=c.execute("""DELETE FROM connection_probe WHERE id=%s AND actor=%s AND scope=%s
                        AND kind=%s AND status='passed' AND expires_at>now() RETURNING config,tools""",
                        (proof_id,g.owner,scope,kind)).fetchone()
                    if not proof or not connections.same_config(config,proof["config"]):
                        abort(400,description=tr('The connection test expired or the settings changed. Test again.'))
                    tools=proof["tools"]
                description=request.form.get("description",old["description"] if old else "").strip()
                if len(description)>300 or "\0" in description: abort(400)
                default=owner is None and kind=="models" and bool(request.form.get("is_default"))
                new_chats=kind!="models" and bool(request.form.get("new_chats"))
                if default and kind=="models":
                    c.execute("UPDATE runtime_connection SET is_default=false WHERE kind='models' AND is_default")
                if old:
                    c.execute("UPDATE runtime_connection SET label=%s,config=%s,is_default=%s,new_chats=%s,description=%s WHERE id=%s",(label,Jsonb(config),default,new_chats,description,key))
                    if mcp_oauth.moved(config,old["config"]): mcp_oauth.forget(c,key)
                    if kind=="agents" and config["url"]!=old["config"]["url"]:
                        c.execute("DELETE FROM agent_task WHERE connection_id=%s",(key,))
                    mcp_tools.save_permissions(c,key,request.form)
                    if tools is not None: mcp_tools.record(c,key,tools)
                else:
                    key=c.execute("""INSERT INTO runtime_connection(owner_id,kind,label,config,is_default,new_chats,description)
                        VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id""",(owner,kind,label,Jsonb(config),default,new_chats,description)).fetchone()["id"]
                    if tools is not None: mcp_tools.record(c,key,tools)
                    chat=suggested_chat(c,owner,request.args.get("source_run",type=UUID)) if owner else None
                    if chat and kind!="models":
                        # Turn the suggested connection on where it was requested.
                        c.execute("""UPDATE analysis_session SET tool_settings=jsonb_set(tool_settings,ARRAY[%s],
                            coalesce(tool_settings->%s,'[]'::jsonb) || jsonb_build_array(%s::text)) WHERE id=%s""",
                            (kind,kind,key,chat["id"]))
                        return redirect(url_for("conversation",sid=chat["id"],_anchor="compose"))
            notice="deleted" if request.form.get("action")=="delete" else "saved" if old else "created"
            return redirect(url_for("manage_connections",scope=scope,group=group or None,notice=notice))
        rows=c.execute("""SELECT n.*,(SELECT count(*) FROM connection_tool t WHERE t.connection_id=n.id AND NOT t.reviewed) AS unreviewed
            FROM runtime_connection n WHERE owner_id IS NOT DISTINCT FROM %s ORDER BY kind,label""",(owner,)).fetchall()
        _, connection_defaults = catalog.available(c, g.owner)
        key=request.args.get("edit") or request.args.get("remove")
        row=connection_row(c,key,owner) if key else None
        offered=c.execute("""SELECT id,label,description,kind FROM runtime_connection WHERE owner_id IS NULL
            AND kind IN ('servers','agents') ORDER BY kind DESC,label""").fetchall() if owner else []
        allowed=catalog.organization_resources(c,g.owner)
        offered=[row for row in offered if row["kind"] not in allowed or row["id"] in allowed[row["kind"]]]
        logins=mcp_oauth.states(c,g.owner)
        tools=mcp_tools.rows(c,row["id"]) if row and row["kind"]=="servers" else []
        values={}
        source_chat=None
        if "source_run" in request.args:
            source=request.args.get("source_run",type=UUID)
            if not source or scope!="personal" or row: abort(404)
            run=suggested_chat(c,owner,source)
            values=connection_draft(run["draft"]) if run else None
            if not values or values["kind"]!=request.args.get("new"): abort(404)
            source_chat=run["id"]
    mode="delete" if request.args.get("remove") else "edit" if row else "add" if request.args.get("new") else "list"
    kind=row["kind"] if row else request.args.get("new","models")
    if kind not in ("models","agents","servers"): abort(404)
    notice={"created":tr('Connection added.'),"saved":tr('Changes saved.'),"deleted":tr('Connection deleted.')}.get(request.args.get("notice"))
    notice=notice or {"connected":tr('Signed in. The connection is ready to use.'),"declined":tr('Sign-in was not completed.'),
        "failed":tr('The sign-in server did not accept the request. Try again.'),
        "disconnected":tr('Signed out of the connection.')}.get(request.args.get("login"))
    return render_template("connections.html",scope=scope,offered=offered,logins=logins,redirect_uri=mcp_oauth.redirect_uri(),entries=rows,tools=tools,source_chat=source_chat,group=group,mode=mode,kind=kind,row=row,
                           shared_default_model=connection_defaults["model"], values=values,arguments=row["config"]["config"].get("args",[]) if row and kind=="servers" else [],notice=notice)


def manage_skills():
    with db() as c:
        if request.method=="GET":
            skills=user_skills.entries(c,g.owner)
            skill_library.add_updates(c,skills)
            for skill in skills:
                skill["files"]=skill_files.listing(c,skill["bundle"])
                skill["trials"]=c.execute("""SELECT id,prompt,created_at,revision=%s AS current FROM skill_trial
                    WHERE owner_id=%s AND name=%s ORDER BY created_at DESC LIMIT 5""",
                    ("" if skill["builtin"] else user_skills.revision(skill),g.owner,skill["name"])).fetchall()
            return render_template("skills.html",skills=skills,samples=c.execute("SELECT id,name FROM quality_sample WHERE %s OR NOT reported ORDER BY name",(g.is_admin,)).fetchall(),stores=[store for store in visible_stores(c) if permits(store["role"],"analyze")])

        action=request.form.get("action")
        name=request.form.get("name")
        if not user_skills.valid_name(name): abort(400)
        builtin=c.execute("SELECT 1 FROM builtin_skill WHERE name=%s",(name,)).fetchone() is not None
        if action=="save":
            skill=user_skills.validated_skill(dict(request.form))
            if skill is None:
                abort(400,description=tr('Enter a valid skill name, description, and Markdown instructions.'))
            if builtin:
                abort(409,description=tr('A skill with this name already exists.'))
            draft=request.form.get("draft")=="1"
            title=user_skills.display_title(request.form.get("title"))
            if title is None: abort(400,description=tr('Enter a display name of at most 60 characters.'))
            if draft and request.form.get("replace"):
                saved=c.execute("""SELECT title,description,body,bundle FROM personal_skill
                    WHERE owner_id=%s AND name=%s FOR UPDATE""",(g.owner,name)).fetchone()
                if not saved or user_skills.revision(saved)!=request.form["replace"]:
                    abort(409,description=tr('This skill changed after the draft was shown. Reload the chat and compare again.'))
                c.execute("UPDATE personal_skill SET description=%s,body=%s,enabled=true WHERE owner_id=%s AND name=%s",
                          (skill["description"],skill["body"],g.owner,name))
            elif request.form.get("edit")=="1" and not draft:
                saved=c.execute("SELECT title,bundle FROM personal_skill WHERE owner_id=%s AND name=%s FOR UPDATE",(g.owner,name)).fetchone()
                if not saved: abort(404)
                bundle=skill_files.from_uploads(c,request.files.getlist("files"),saved["bundle"],request.form.getlist("remove_file"))
                c.execute("""UPDATE personal_skill SET title=%s,description=%s,body=%s,bundle=%s WHERE owner_id=%s AND name=%s""",
                    (title if "title" in request.form else saved["title"],skill["description"],skill["body"],bundle,g.owner,name))
            else:
                created=c.execute("""INSERT INTO personal_skill(owner_id,name,title,description,body,bundle)
                    VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING name""",
                    (g.owner,name,title,skill["description"],skill["body"],
                     skill_files.from_uploads(c,request.files.getlist("files")))).fetchone()
                if not created: abort(409,description=tr('A skill with this name already exists.'))
            if draft and request.form.get("source_session"):
                try: sid=UUID(request.form["source_session"])
                except ValueError: abort(400)
                if not c.execute("""UPDATE authorized_session
                    SET tool_settings=CASE WHEN tool_settings ? 'skills' AND NOT (tool_settings->'skills') ? %s
                        THEN jsonb_set(tool_settings,'{skills}',(tool_settings->'skills') || jsonb_build_array(%s::text))
                        ELSE tool_settings END
                    WHERE id=%s AND owner_id=%s AND expires_at>now() RETURNING id""",(name,name,sid,g.owner)).fetchone():
                    abort(404)
                return redirect(url_for("conversation",sid=sid))
        elif action=="update":
            skill_library.update_copy(c,name,request.form["release"],request.form["digest"])
        elif action=="toggle":
            enabled=request.form.get("enabled")=="1"
            if builtin:
                c.execute("""INSERT INTO builtin_skill_preference(owner_id,name,enabled) VALUES (%s,%s,%s)
                    ON CONFLICT(owner_id,name) DO UPDATE SET enabled=excluded.enabled""",(g.owner,name,enabled))
            elif not c.execute("""UPDATE personal_skill SET enabled=%s WHERE owner_id=%s AND name=%s
                RETURNING name""",(enabled,g.owner,name)).fetchone(): abort(404)
        elif action=="delete":
            if builtin: abort(400)
            if not c.execute("DELETE FROM personal_skill WHERE owner_id=%s AND name=%s RETURNING name",
                             (g.owner,name)).fetchone(): abort(404)
        else:
            abort(400)
    return redirect(url_for("manage_skills"))


def init_app(app):
    app.post("/settings/connections/<scope>/test")(test_connection)
    app.post("/settings/connections/<scope>/agent-card")(agent_card)
    app.get("/settings/connections/<scope>/test/<uuid:pid>")(probe_status)
    app.route("/settings/connections/<scope>",methods=["GET","POST"])(manage_connections)
    app.route("/settings/skills",methods=["GET","POST"])(manage_skills)

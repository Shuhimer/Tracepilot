from . import blobs, catalog, answer_preview, connections, mcp_http, mcp_sse
from .review import compare_reports
from .charts import chart_view
import mistune
import nh3
from .report_schema import valid_report
from itertools import groupby
from urllib.parse import urlsplit, unquote
import hashlib
import hmac
from pathlib import PurePosixPath
import json
import os
from uuid import UUID, uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from flask import Flask, Response, abort, g, jsonify, redirect, render_template, request, url_for
from werkzeug.security import check_password_hash

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 8 * 1024 * 1024
users = json.loads(os.environ["USERS_JSON"])
admin_ids = json.loads(os.getenv("ADMIN_USERS_JSON", "[]"))
if not isinstance(admin_ids, list) or not all(isinstance(uid, str) and uid in users for uid in admin_ids):
    raise ValueError("ADMIN_USERS_JSON must be an array of configured user IDs")
administrators = frozenset(admin_ids)


def db():
    return psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row)


def token(run):
    return hmac.new(os.environ["WORKER_SECRET"].encode(), str(run).encode(), hashlib.sha256).hexdigest()


@app.before_request
def authenticate():
    if request.path == "/health" or request.endpoint == "static":
        return
    if request.path.startswith("/internal/"):
        # Every internal handler independently verifies a run-scoped credential.
        return
    auth = request.authorization
    if not auth or auth.type.lower() != "basic" or auth.username not in users or not check_password_hash(users[auth.username], auth.password or ""):
        return "로그인이 필요합니다", 401, {"WWW-Authenticate": 'Basic realm="Workspace", charset="UTF-8"'}
    g.owner = auth.username
    g.is_admin = auth.username in administrators
    if request.method == "POST" and request.headers.get("Origin") != os.environ["PUBLIC_ORIGIN"]:
        abort(403)


@app.after_request
def headers(response):
    if request.endpoint != "plotly_asset" or response.status_code not in (200,304):
        response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Content-Security-Policy"] = "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; form-action 'self'"
    return response


app.jinja_env.globals["chart_view"]=chart_view


@app.get("/assets/plotly-6.5.0.js")
def plotly_asset():
    from pathlib import Path
    import plotly
    from flask import send_from_directory
    return send_from_directory(Path(plotly.__file__).parent/"package_data","plotly.min.js",
                               mimetype="application/javascript",max_age=31536000)


@app.get("/health")
def health():
    return "ok"


def recent_sessions(c):
    return c.execute("""SELECT a.id,s.name,a.expires_at,latest.status,a.title AS topic
            FROM analysis_session a JOIN personal_storage s ON s.id=a.storage_id
            LEFT JOIN LATERAL (SELECT status FROM analysis_run WHERE session_id=a.id ORDER BY created_at DESC,id DESC LIMIT 1) latest ON true
            WHERE a.owner_id=%s AND expires_at>now() ORDER BY expires_at DESC""",(g.owner,)).fetchall()


@app.context_processor
def page_sidebar():
    if request.endpoint not in {"explore","admin_storage","published","manage_connections"}: return {}
    with db() as c:
        return {"sidebar_spaces":c.execute("SELECT id,name FROM personal_storage WHERE owner_id=%s ORDER BY name",(g.owner,)).fetchall(),
                "sessions":recent_sessions(c)}


@app.get("/")
def home():
    view = request.args.get("view","home")
    if view not in ("home","files","chats","reports"): abort(404)
    with db() as c:
        stores = c.execute("SELECT * FROM personal_storage WHERE owner_id=%s ORDER BY name", (g.owner,)).fetchall()
        sessions = recent_sessions(c)
        questions = c.execute("""SELECT r.id,r.session_id,s.name,r.interaction->>'question' AS question
            FROM analysis_run r JOIN analysis_session a ON a.id=r.session_id JOIN personal_storage s ON s.id=a.storage_id
            WHERE a.owner_id=%s AND a.expires_at>now() AND r.status='succeeded' AND r.interaction->>'question' IS NOT NULL
            AND NOT EXISTS (SELECT 1 FROM analysis_run reply WHERE reply.session_id=a.id AND reply.request_key=r.id)
            ORDER BY r.created_at,r.id""",(g.owner,)).fetchall() if view in ("home","chats") else []
        pubs = c.execute("SELECT id,report->>'title' AS title FROM publication WHERE owner_id=%s OR %s=ANY(readers)", (g.owner,g.owner)).fetchall()
        if view=="home": labels,defaults=catalog.available(c,g.owner)
    if view == "home":
        space = request.args.get("space")
        current = next((store for store in stores if str(store["id"]) == space or (not space and store["is_personal_default"])), None)
        if space and not current: abort(404)
        return render_template("session.html", session=None, current=current, runs=[], key=uuid4(),
                               sessions=sessions, stores=stores, questions=questions,catalog=labels,defaults=defaults,default_model=defaults["model"])
    return render_template("home.html", view=view, stores=stores, sessions=sessions, pubs=pubs, questions=questions,pending_sessions={q["session_id"] for q in questions})


@app.post("/storage")
def storage():
    name = request.form["name"].strip()
    if not 0 < len(name) <= 100:
        abort(400)
    with db() as c:
        store=c.execute("INSERT INTO personal_storage(owner_id,name) VALUES (%s,%s) RETURNING id", (g.owner,name)).fetchone()
    return redirect(url_for("explore",sid=store["id"]))


def valid_path(value, empty=False):
    if empty and not value:
        return ""
    if not value or len(value)>1024 or any(ord(ch)<32 or ch==chr(92) for ch in value) or any(p in ("",".","..") or len(p.encode())>255 for p in value.split("/")):
        abort(400)
    return value


def accessible_storage(c,sid,lock=False,owner_only=False):
    sql = "SELECT * FROM personal_storage WHERE id=%s"
    params = [sid]
    if owner_only or not g.is_admin:
        sql += " AND owner_id=%s"
        params.append(g.owner)
    row = c.execute(sql + (" FOR UPDATE" if lock else ""), params).fetchone()
    if not row: abort(404)
    return row


@app.get("/admin/storage")
def admin_storage():
    if not g.is_admin: abort(403)
    query=request.args.get("q","").strip()
    with db() as c:
        stores=c.execute("""SELECT s.id,s.name,s.owner_id,count(f.path) AS files,
            coalesce(sum(f.size_bytes),0) AS bytes FROM personal_storage s
            LEFT JOIN workspace_file f ON f.storage_id=s.id
            WHERE strpos(lower(s.name),lower(%s))>0 OR strpos(lower(s.owner_id),lower(%s))>0
            GROUP BY s.id ORDER BY s.owner_id,s.name,s.id""",(query,query)).fetchall()
    return render_template("admin_storage.html",stores=stores,query=query)


@app.post("/admin/storage/<uuid:sid>/rename")
def rename_storage(sid):
    if not g.is_admin: abort(403)
    name=request.form["name"].strip()
    if not 0 < len(name) <= 100: abort(400)
    with db() as c:
        accessible_storage(c,sid,lock=True)
        c.execute("UPDATE personal_storage SET name=%s WHERE id=%s",(name,sid))
    return redirect(url_for("explore",sid=sid))


@app.get("/storage/<uuid:sid>")
def explore(sid):
    folder=valid_path(request.args.get("folder",""),empty=True)
    prefix=folder+"/" if folder else ""
    with db() as c:
        store=accessible_storage(c,sid)
        query=request.args.get("find","").strip()[:1024]
        matches=matching_files(c,sid,query) if query else []
        rows=c.execute("SELECT path,size_bytes FROM workspace_file WHERE storage_id=%s AND starts_with(path,%s) ORDER BY path",(sid,prefix)).fetchall()
        folders=c.execute("SELECT path FROM workspace_folder WHERE storage_id=%s AND starts_with(path,%s) AND path<>%s",(sid,prefix,folder)).fetchall()
        root_dirs=c.execute("""SELECT DISTINCT split_part(path,'/',1) AS name FROM (
            SELECT path FROM workspace_folder WHERE storage_id=%s UNION ALL
            SELECT path FROM workspace_file WHERE storage_id=%s AND strpos(path,'/')>0) paths ORDER BY name""",(sid,sid)).fetchall()
    dirs={r["path"][len(prefix):].split("/")[0] for r in folders}
    files=[]
    for row in rows:
        name=row["path"][len(prefix):]
        if "/" in name: dirs.add(name.split("/")[0])
        else: files.append(dict(row,name=name))
    return render_template("files.html",store=store,folder=folder,prefix=prefix,root_dirs=root_dirs,dirs=sorted(dirs),files=files,query=query,matches=matches)


def file_bytes(c,sid,path):
    row=c.execute("SELECT f.blob,d.csv_text FROM workspace_file f LEFT JOIN dataset d ON d.id=f.legacy_id WHERE f.storage_id=%s AND path=%s",(sid,path)).fetchone()
    if not row: abort(404)
    return blobs.read(sid,row["blob"]) if row["blob"] else row["csv_text"].encode()


@app.get("/storage/<uuid:sid>/download")
def download(sid):
    from flask import send_file
    from io import BytesIO
    path=valid_path(request.args["path"])
    with db() as c:
        accessible_storage(c,sid)
        return send_file(BytesIO(file_bytes(c,sid,path)),as_attachment=True,download_name=PurePosixPath(path).name,mimetype="application/octet-stream")


def raster(data):
    if data.startswith(b"\x89PNG\r\n\x1a\n"): return "image/png"
    if data.startswith(b"\xff\xd8\xff"): return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"): return "image/gif"
    if data.startswith(b"RIFF") and data[8:12]==b"WEBP": return "image/webp"
    return None


def image_response(data):
    mime = raster(data)
    if not mime: abort(415)
    return Response(data,mimetype=mime)


@app.get("/storage/<uuid:sid>/image")
def preview(sid):
    with db() as c:
        accessible_storage(c,sid)
        return image_response(file_bytes(c,sid,valid_path(request.args["path"])))


def writable(c,sid):
    accessible_storage(c,sid,lock=True)
    if c.execute("SELECT 1 FROM analysis_run WHERE storage_id=%s AND status='running'",(sid,)).fetchone():
        abort(409,description="분석이 끝나면 다시 시도하세요.")


def child_path(folder,name):
    if "/" in valid_path(name): abort(400)
    return valid_path(folder+"/"+name if folder else name)


def check_destination(c,sid,path,replace=False):
    clash=c.execute("""SELECT 1 FROM workspace_folder WHERE storage_id=%s AND (path=%s OR starts_with(path,%s))
        UNION ALL SELECT 1 FROM workspace_file WHERE storage_id=%s AND
        (starts_with(path,%s) OR starts_with(%s,path||'/') OR (path=%s AND NOT %s)) LIMIT 1""",
        (sid,path,path+"/",sid,path+"/",path,path,replace)).fetchone()
    if clash: abort(409,description="같은 이름의 파일 또는 폴더가 있습니다.")


def personal_space(c):
    return c.execute("""INSERT INTO personal_storage(owner_id,name,is_personal_default)
                VALUES (%s,'개인 대화 파일',true) ON CONFLICT (owner_id) WHERE is_personal_default
                DO UPDATE SET owner_id=excluded.owner_id RETURNING id""",(g.owner,)).fetchone()


@app.post("/storage/personal/files", defaults={"sid":None})
@app.post("/storage/<uuid:sid>/files")
def upload(sid):
    folder=valid_path(request.form.get("folder",""),empty=True)
    sources=request.files.getlist("file")
    directories=request.form.getlist("directory")
    if not sources and not directories: abort(400)
    def destination(relative):
        valid_path(relative)
        return valid_path(folder+"/"+relative if folder else relative)
    with db() as c:
        if sid is None: sid=personal_space(c)["id"]
        writable(c,sid)
        for directory in directories:
            path=destination(directory)
            if c.execute("SELECT 1 FROM workspace_file WHERE storage_id=%s AND (path=%s OR starts_with(%s,path||'/'))",(sid,path,path)).fetchone():
                abort(409)
            c.execute("INSERT INTO workspace_folder VALUES (%s,%s) ON CONFLICT DO NOTHING",(sid,path))
        for source in sources:
            path=destination(source.filename)
            check_destination(c,sid,path,replace=True)
            data=source.read()
            blob=uuid4()
            blobs.put(sid,blob,data)
            c.execute("""INSERT INTO workspace_file VALUES (%s,%s,%s,NULL,%s)
                ON CONFLICT(storage_id,path) DO UPDATE SET blob=excluded.blob,legacy_id=NULL,size_bytes=excluded.size_bytes""",(sid,path,blob,len(data)))
    if request.headers.get("Accept")=="application/json":
        return jsonify(storage=str(sid))
    return redirect(url_for("explore",sid=sid,folder=folder))


def matching_files(c,sid,query):
    rows=c.execute("""SELECT path FROM workspace_file WHERE storage_id=%s
        AND strpos(lower(path),lower(%s))>0 ORDER BY path LIMIT 40""",(sid,query)).fetchall()
    return [row["path"] for row in rows]


@app.get("/storage/<uuid:sid>/search")
def search_files(sid):
    with db() as c:
        accessible_storage(c,sid)
        query=request.args.get("q","")[:1024]
        if request.args.get("folders")!="1": return jsonify(matching_files(c,sid,query))
        rows=c.execute("""WITH entries AS (
            SELECT path,false AS directory FROM workspace_file WHERE storage_id=%s
            UNION ALL SELECT path,true FROM workspace_folder WHERE storage_id=%s
        ), parts AS (SELECT string_to_array(path,'/') AS names,directory FROM entries),
        paths AS (
            SELECT array_to_string(names[1:n],'/') ||
                CASE WHEN n<cardinality(names) OR directory THEN '/' ELSE '' END AS path
            FROM parts CROSS JOIN LATERAL generate_series(1,cardinality(names)) n
        ) SELECT DISTINCT path FROM paths WHERE strpos(lower(path),lower(%s))>0 ORDER BY path LIMIT 40""",(sid,sid,query)).fetchall()
        return jsonify([row["path"] for row in rows])


@app.post("/storage/<uuid:sid>/manage")
def manage_file(sid):
    folder=valid_path(request.form.get("folder",""),empty=True)
    action=request.form["action"]
    with db() as c:
        writable(c,sid)
        if action=="mkdir":
            dest=child_path(folder,request.form["name"])
            check_destination(c,sid,dest)
            c.execute("INSERT INTO workspace_folder VALUES (%s,%s)",(sid,dest))
        elif action in ("copy","move"):
            path=valid_path(request.form["source"])
            dest=child_path(folder,path.rsplit("/",1)[-1])
            if dest==path or dest.startswith(path+"/"): abort(409,description="다른 대상 폴더를 선택하세요.")
            check_destination(c,sid,dest)
            count=0
            for table,columns in (("workspace_file",",blob,legacy_id,size_bytes"),("workspace_folder","")):
                where=" WHERE storage_id=%s AND (path=%s OR starts_with(path,%s))"
                if action=="copy":
                    sql="INSERT INTO "+table+" SELECT storage_id,%s||substr(path,%s)"+columns+" FROM "+table
                else:
                    sql="UPDATE "+table+" SET path=%s||substr(path,%s)"
                count+=c.execute(sql+where,(dest,len(path)+1,sid,path,path+"/")).rowcount
            if not count: abort(404)
            if action=="move" and "/" in path:
                c.execute("INSERT INTO workspace_folder VALUES (%s,%s) ON CONFLICT DO NOTHING",(sid,path.rpartition("/")[0]))
        elif action in ("rename","delete"):
            path=child_path(folder,request.form["source"])
            if action=="rename":
                dest=child_path(folder,request.form["name"])
                check_destination(c,sid,dest)
            count=0
            for table in ("workspace_file","workspace_folder"):
                where=" WHERE storage_id=%s AND (path=%s OR starts_with(path,%s))"
                if action=="delete":
                    result=c.execute("DELETE FROM "+table+where,(sid,path,path+"/"))
                else:
                    result=c.execute("UPDATE "+table+" SET path=%s||substr(path,%s)"+where,(dest,len(path)+1,sid,path,path+"/"))
                count+=result.rowcount
            if not count: abort(404)
        else: abort(400)
        if folder:
            c.execute("INSERT INTO workspace_folder VALUES (%s,%s) ON CONFLICT DO NOTHING",(sid,folder))
    return redirect(url_for("explore",sid=sid,folder=folder))


def connection_owner(scope):
    if scope not in ("personal","shared"): abort(404)
    if scope=="shared" and not g.is_admin: abort(403)
    return g.owner if scope=="personal" else None


def connection_row(c,key,owner):
    row=c.execute("SELECT * FROM runtime_connection WHERE id=%s AND owner_id IS NOT DISTINCT FROM %s",(key,owner)).fetchone()
    if not row: abort(404)
    return row


@app.post("/settings/connections/<scope>/test")
def test_connection(scope):
    owner=connection_owner(scope)
    with db() as c:
        old=connection_row(c,request.form["id"],owner) if request.form.get("id") else None
        kind=old["kind"] if old else request.form.get("kind")
        if kind not in ("models","servers","agents"): abort(400)
        config=connections.form_config(request.form,kind,owner is not None,old["config"] if old else {})
    queued=kind=="servers" and not config["config"].get("url")
    if not queued:
        if kind=="servers":
            transport=mcp_sse if config["config"]["type"]=="sse" else mcp_http
            ok,message=transport.probe(config,owner is not None)
        else: ok,message=connections.test_http(kind,config,owner is not None)
        if not ok: return jsonify(message=message),422
    with db() as c:
        if queued:
            c.execute("SELECT pg_advisory_xact_lock(hashtext(%s))",(g.owner,))
            if c.execute("SELECT 1 FROM connection_probe WHERE actor=%s AND status IN ('queued','running') AND expires_at>now()",(g.owner,)).fetchone():
                return jsonify(message="MCP 테스트가 이미 진행 중입니다."),409
        row=c.execute("""INSERT INTO connection_probe(actor,scope,kind,config,status) VALUES (%s,%s,%s,%s,%s)
            RETURNING id,status""",(g.owner,scope,kind,Jsonb(config),"queued" if queued else "passed")).fetchone()
    return jsonify(row)


@app.get("/settings/connections/<scope>/test/<uuid:pid>")
def probe_status(scope,pid):
    connection_owner(scope)
    with db() as c:
        row=c.execute("SELECT status FROM connection_probe WHERE id=%s AND actor=%s AND scope=%s AND expires_at>now()",(pid,g.owner,scope)).fetchone()
        if not row: abort(404)
    return jsonify(row)


@app.get("/internal/<uuid:pid>/probe")
def probe_config(pid):
    if not hmac.compare_digest(request.headers.get("Authorization",""),"Bearer "+token("probe-"+str(pid))): abort(403)
    with db() as c:
        row=c.execute("""SELECT config FROM connection_probe WHERE id=%s AND kind='servers'
            AND status IN ('queued','running') AND expires_at>now()""",(pid,)).fetchone()
        if not row: abort(404)
    config=dict(row["config"]["config"])
    if row["config"].get("token"): config["env"]={"MCP_TOKEN":connections.credential(row["config"])}
    return jsonify(config)


@app.route("/settings/connections/<scope>",methods=["GET","POST"])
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
                config=connections.form_config(request.form,kind,owner is not None,old["config"] if old else {})
                if not old or not connections.same_config(config,old["config"]):
                    try: proof_id=UUID(request.form.get("proof",""))
                    except ValueError: abort(400,description="먼저 현재 설정으로 연결 테스트를 완료하세요.")
                    proof=c.execute("""DELETE FROM connection_probe WHERE id=%s AND actor=%s AND scope=%s
                        AND kind=%s AND status='passed' AND expires_at>now() RETURNING config""",
                        (proof_id,g.owner,scope,kind)).fetchone()
                    if not proof or not connections.same_config(config,proof["config"]):
                        abort(400,description="연결 테스트가 만료되었거나 설정이 달라졌습니다. 다시 테스트하세요.")
                default=owner is None and bool(request.form.get("is_default"))
                if default and kind=="models":
                    c.execute("UPDATE runtime_connection SET is_default=false WHERE kind='models' AND is_default")
                if old:
                    c.execute("UPDATE runtime_connection SET label=%s,config=%s,is_default=%s WHERE id=%s",(label,Jsonb(config),default,key))
                else:
                    c.execute("INSERT INTO runtime_connection(owner_id,kind,label,config,is_default) VALUES (%s,%s,%s,%s,%s)",(owner,kind,label,Jsonb(config),default))
            notice="deleted" if request.form.get("action")=="delete" else "saved" if old else "created"
            return redirect(url_for("manage_connections",scope=scope,group=group or None,notice=notice))
        rows=c.execute("SELECT * FROM runtime_connection WHERE owner_id IS NOT DISTINCT FROM %s ORDER BY kind,label",(owner,)).fetchall()
        key=request.args.get("edit") or request.args.get("remove")
        row=connection_row(c,key,owner) if key else None
    mode="delete" if request.args.get("remove") else "edit" if row else "add" if request.args.get("new") else "list"
    kind=row["kind"] if row else request.args.get("new","models")
    if kind not in ("models","agents","servers"): abort(404)
    notice={"created":"연결을 등록했습니다.","saved":"변경 사항을 저장했습니다.","deleted":"연결을 삭제했습니다."}.get(request.args.get("notice"))
    return render_template("connections.html",scope=scope,entries=rows,group=group,mode=mode,kind=kind,row=row,
                           values={},arguments=row["config"]["config"].get("args",[]) if row and kind=="servers" else [],notice=notice)


def selected_tools(c):
    c.execute("SELECT pg_advisory_xact_lock_shared(51983419)")
    labels,_=catalog.available(c,g.owner)
    model=request.form.get("model","")
    if model and model not in labels["models"]: abort(400)
    effort=request.form.get("reasoning_effort","")
    if effort not in ("","low","medium","high"): abort(400)
    settings={"model":model,"reasoning_effort":effort}
    for group in ("packages","servers","agents"):
        available=labels[group]
        selected=set(request.form.getlist(group))
        if selected-available.keys(): abort(400)
        if group!="packages" and not selected and not request.form.get("tool_selection"):
            selected=set(available)
        settings[group]=sorted(selected)
    return settings


@app.post("/sessions")
def create_session():
    with db() as c:
        if request.form.get("storage"):
            store=accessible_storage(c,request.form["storage"],owner_only=True)
        else:
            store=personal_space(c)
        reference=request.form.get("reference","")
        if reference and not c.execute("SELECT 1 FROM workspace_file WHERE storage_id=%s AND path=%s",(store["id"],reference)).fetchone():
            abort(404)
        if "prompt" in request.form:
            prompt=request.form["prompt"].strip()
            if not 0 < len(prompt) <= 16000: abort(400)
            try: key=UUID(request.form["key"])
            except ValueError: abort(400)
            c.execute("INSERT INTO analysis_session(id,owner_id,storage_id,tool_settings) VALUES (%s,%s,%s,%s) ON CONFLICT (id) DO NOTHING",(key,g.owner,store["id"],Jsonb(selected_tools(c))))
            row=c.execute("SELECT id FROM analysis_session WHERE id=%s AND owner_id=%s AND storage_id=%s AND expires_at>now()",(key,g.owner,store["id"])).fetchone()
            if not row: abort(409)
            try: c.execute("SELECT submit_analysis(%s,%s,%s,%s)",(g.owner,key,key,prompt))
            except psycopg.errors.RaiseException: abort(409)
        else:
            row=c.execute("INSERT INTO analysis_session(owner_id,storage_id,tool_settings) VALUES (%s,%s,%s) RETURNING id",(g.owner,store["id"],Jsonb(selected_tools(c)))).fetchone()
    return redirect(url_for("conversation",sid=row["id"],reference=reference or None))


def preview_items(c,run):
    items=[]
    rid=run["id"]
    if run["status"]=="succeeded":
        if run["report"]:
            items.append(dict(label=run["report"]["title"],kind="report",path="report.json",url=url_for("preview_content",rid=rid,path="report.json")))
        for index,image in enumerate((run["interaction"] or {}).get("images",[])):
            items.append(dict(label=image["path"],kind="image",path=image["path"],url=url_for("chat_image",rid=rid,index=index)))
    if run["status"] in ("running","succeeded"):
        for row in c.execute("SELECT path,kind,revision FROM run_preview WHERE run_id=%s ORDER BY path",(rid,)):
            if items and any(item["path"]==row["path"] for item in items): continue
            items.append(dict(label=row["path"],kind=row["kind"],path=row["path"],url=url_for("preview_content",rid=rid,path=row["path"],v=row["revision"])))
    if "html" in run["prompt"].lower():
        items.sort(key=lambda item:item["kind"]!="html")
    return items


@app.get("/runs/<uuid:rid>/preview")
def preview_content(rid):
    path=valid_path(request.args["path"])
    with db() as c:
        run=c.execute("""SELECT r.session_id,r.status,r.report FROM analysis_run r JOIN analysis_session a ON a.id=r.session_id
            WHERE r.id=%s AND a.owner_id=%s AND a.expires_at>now() AND r.status IN ('running','succeeded')""",(rid,g.owner)).fetchone()
        if not run: abort(404)
        if path=="report.json" and run["status"]=="succeeded" and run["report"]:
            pub=c.execute("SELECT report,readers FROM publication WHERE source_session=%s AND owner_id=%s",(run["session_id"],g.owner)).fetchone()
            return render_template("review.html",rid=rid,report=run["report"],readers=pub["readers"] if pub else [],
                                   comparison=compare_reports(pub["report"] if pub else None,run["report"]))
        row=c.execute("SELECT kind,body FROM run_preview WHERE run_id=%s AND path=%s",(rid,path)).fetchone()
        if not row: abort(404)
        data=bytes(row["body"])
        if row["kind"]=="html":
            if request.args.get("download")=="1":
                from flask import send_file
                from io import BytesIO
                return send_file(BytesIO(data),as_attachment=True,download_name=PurePosixPath(path).name,mimetype="application/octet-stream")
            tags=set("main article section header footer h1 h2 h3 h4 p blockquote ul ol li dl dt dd table caption thead tbody tfoot tr th td strong em b i small br hr pre code".split())
            content=nh3.clean(data.decode("utf-8"),tags=tags,attributes={},clean_content_tags={"script","style","head","svg","iframe","template"})
            return render_template("html_preview.html",content=content,rid=rid,path=path)
        if row["kind"]=="image": return image_response(data)
        if row["kind"]=="report": return render_template("table.html",report=json.loads(data))
        return render_template("markdown.html",content=markdown_preview(data.decode("utf-8")))


class DocumentRenderer(mistune.HTMLRenderer):
    def image(self,text,url,title=None):
        return text

    def link(self,text,url,title=None):
        return text


markdown_preview=mistune.create_markdown(renderer=DocumentRenderer(escape=True),plugins=["table","strikethrough"])


@app.template_filter("chat_markdown")
def chat_markdown(value,sid):
    from markupsafe import Markup
    class ChatRenderer(mistune.HTMLRenderer):
        def image(self,text,url,title=None):
            try: parsed=urlsplit(url)
            except ValueError: return text
            path=unquote(parsed.path).removeprefix("./")
            if parsed.scheme or parsed.netloc or any(part in ("",".","..") for part in path.split("/")):
                return text
            return super().image(text,url_for("preview",sid=sid,path=path),title)
        def link(self,text,url,title=None):
            if not url.lower().startswith(("https://","http://")): return text
            return super().link(text,url,title)
    return Markup(mistune.create_markdown(renderer=ChatRenderer(escape=True),plugins=["table","strikethrough"])(value))


@app.route("/internal/<uuid:rid>/preview",methods=["PUT","DELETE"])
def stage_preview(rid):
    path=valid_path(request.args["path"])
    with db() as c:
        active_run(c,rid)
        data=request.get_data()
        kind=None
        if request.method=="PUT":
            if path=="report.json" and len(data)<=500000:
                try:
                    if valid_report(json.loads(data)): kind="report"
                except (UnicodeError,ValueError): pass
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


@app.get("/sessions/<uuid:sid>")
def conversation(sid):
    with db() as c:
        session = c.execute("SELECT a.id,a.title,a.storage_id,a.tool_settings,s.name FROM analysis_session a JOIN personal_storage s ON s.id=a.storage_id WHERE a.id=%s AND a.owner_id=%s AND expires_at>now()", (sid,g.owner)).fetchone()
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
        runs=c.execute(f"""SELECT id,created_at,request_key,prompt,answer,status,failure_reason,report,interaction,
            EXISTS(SELECT FROM analysis_run reply WHERE reply.session_id=r.session_id AND reply.request_key=r.id) AS answered
            FROM analysis_run r WHERE session_id=%s {boundary}
            ORDER BY created_at {ordering},id {ordering} LIMIT %s""",[*params,60 if "active" in request.args else 21]).fetchall()
        more=len(runs)>20
        if "active" not in request.args: runs=runs[:20]
        if ordering=="DESC": runs.reverse()
        if request.args.get("fragment")!="1":
            labels,defaults=catalog.available(c,g.owner)
            sessions=recent_sessions(c)
            stores=c.execute("SELECT id,name FROM personal_storage WHERE owner_id=%s ORDER BY name",(g.owner,)).fetchall()
        for run in runs:
            run["previews"]=preview_items(c,run)
            run["events"]=c.execute("SELECT kind,body FROM chat_event WHERE run_id=%s ORDER BY id",(run["id"],)).fetchall()
            run["events"]=[{"kind":kind,"body":"".join(e["body"] for e in group)} if kind=="text" else
                           {"kind":kind,"body":"\n".join(e["body"] for e in group)}
                           for kind,group in groupby(run["events"],key=lambda e:e["kind"])]
    if request.args.get("fragment")=="1":
        return render_template("turns.html",runs=runs,session=session),200,{"X-More-Turns":str(int(more))}
    return render_template("session.html", session=session, more=more, current={"id":session["storage_id"],"name":session["name"]}, stores=stores, sessions=sessions, runs=runs, key=uuid4(), catalog=labels,defaults=defaults,default_model=defaults["model"])


@app.post("/sessions/<uuid:sid>/title")
def rename_conversation(sid):
    title=request.form.get("title","").strip()
    if not 0<len(title)<=100: abort(400)
    with db() as c:
        if not c.execute("UPDATE analysis_session SET title=%s WHERE id=%s AND owner_id=%s AND expires_at>now() RETURNING id",
                         (title,sid,g.owner)).fetchone(): abort(404)
    return redirect(url_for("conversation",sid=sid))


@app.post("/sessions/<uuid:sid>/settings")
def session_settings(sid):
    with db() as c:
        settings=selected_tools(c)
        if not c.execute("UPDATE analysis_session SET tool_settings=%s WHERE id=%s AND owner_id=%s AND expires_at>now() RETURNING id",
                         (Jsonb(settings),sid,g.owner)).fetchone(): abort(404)
    return redirect(url_for("conversation",sid=sid))


@app.post("/sessions/<uuid:sid>")
def submit(sid):
    prompt = request.form["prompt"].strip()
    if not 0 < len(prompt) <= 16000:
        abort(400)
    try:
        with db() as c:
            key=UUID(request.form["key"])
            if "reasoning_effort" in request.form:
                settings=selected_tools(c)
                if not c.execute("SELECT id FROM analysis_session WHERE id=%s AND owner_id=%s AND expires_at>now() FOR UPDATE",(sid,g.owner)).fetchone(): abort(404)
                repeated=c.execute("SELECT 1 FROM analysis_run WHERE session_id=%s AND request_key=%s",(sid,key)).fetchone()
                if not repeated:
                    c.execute("UPDATE analysis_session SET tool_settings=%s WHERE id=%s",(Jsonb(settings),sid))
            c.execute("SELECT submit_analysis(%s,%s,%s,%s)", (g.owner,sid,key,prompt))
    except ValueError:
        abort(400)
    except psycopg.errors.RaiseException as exc:
        abort(409 if exc.diag.message_primary == "request key conflict" else 404)
    return redirect(url_for("conversation", sid=sid))


@app.post("/sessions/<uuid:sid>/answer/<uuid:rid>")
def answer_question(sid,rid):
    with db() as c:
        row=c.execute("""SELECT r.interaction FROM analysis_run r JOIN analysis_session a ON r.session_id=a.id
            WHERE a.id=%s AND a.owner_id=%s AND a.expires_at>now() AND r.id=%s AND r.status='succeeded'
            FOR UPDATE OF a""",(sid,g.owner,rid)).fetchone()
        if not row or not (row["interaction"] or {}).get("question"): abort(404)
        choice=request.form.get("choice","")
        note=request.form.get("note","").strip()
        if (choice and choice not in row["interaction"]["options"]) or len(note)>8000 or not (choice or note): abort(400)
        prompt=row["interaction"]["question"]+"\n"+"\n".join(filter(None,(choice,note)))
        try:
            c.execute("SELECT submit_analysis(%s,%s,%s,%s)",(g.owner,sid,rid,prompt))
        except psycopg.errors.RaiseException: abort(409)
    return redirect(url_for("conversation",sid=sid))


@app.get("/runs/<uuid:rid>/images/<int:index>")
def chat_image(rid,index):
    with db() as c:
        row=c.execute("""SELECT r.storage_id,r.interaction FROM analysis_run r JOIN analysis_session a ON r.session_id=a.id
            WHERE r.id=%s AND a.owner_id=%s AND a.expires_at>now() AND r.status='succeeded'""",(rid,g.owner)).fetchone()
        images=(row["interaction"] or {}).get("images",[]) if row else []
        if index>=len(images): abort(404)
        return image_response(blobs.read(row["storage_id"],images[index]["blob"]))


@app.post("/publish/<uuid:rid>")
def publish(rid):
    readers = request.form.get("readers","").split()
    if set(readers) - users.keys():
        abort(400)
    with db() as c:
        pub = c.execute("""INSERT INTO publication(owner_id,source_session,report,readers)
          SELECT owner_id,a.id,report,%s FROM analysis_run r JOIN analysis_session a ON a.id=r.session_id
          WHERE r.id=%s AND owner_id=%s AND expires_at>now() AND status='succeeded' AND report IS NOT NULL
          ON CONFLICT(source_session) DO UPDATE SET report=excluded.report,readers=excluded.readers
          RETURNING id,report""", (readers,rid,g.owner)).fetchone()
        if not pub:
            abort(404)
        c.execute("INSERT INTO published_version(publication_id,report) VALUES (%s,%s)",(pub["id"],Jsonb(pub["report"])))
    return redirect(url_for("published", pid=pub["id"]))


@app.get("/p/<uuid:pid>")
def published(pid):
    with db() as c:
        row = c.execute("SELECT owner_id,report FROM publication WHERE id=%s AND (owner_id=%s OR %s=ANY(readers))", (pid,g.owner,g.owner)).fetchone()
        if not row:
            abort(404)
        versions = c.execute("SELECT id,created_at FROM published_version WHERE publication_id=%s ORDER BY created_at DESC",(pid,)).fetchall() if row["owner_id"]==g.owner else []
    return render_template("report.html", report=row["report"],versions=versions,pid=pid)


@app.post("/p/<uuid:pid>/restore/<uuid:vid>")
def restore(pid,vid):
    with db() as c:
        if not c.execute("UPDATE publication p SET report=v.report FROM published_version v WHERE p.id=%s AND p.owner_id=%s AND v.id=%s AND v.publication_id=p.id RETURNING p.id",(pid,g.owner,vid)).fetchone():
            abort(404)
    return redirect(url_for("published",pid=pid))


@app.post("/p/<uuid:pid>/remove")
def unpublish(pid):
    with db() as c:
        if not c.execute("DELETE FROM publication WHERE id=%s AND owner_id=%s RETURNING id",(pid,g.owner)).fetchone():
            abort(404)
    return redirect("/")


def active_run(c, rid):
    if not hmac.compare_digest(request.headers.get("Authorization",""), "Bearer " + token(rid)):
        abort(403)
    row = c.execute("""SELECT r.prompt,r.tool_settings,a.transcript,a.storage_id,a.dataset_id,a.id AS sid
        FROM analysis_run r JOIN analysis_session a ON a.id=r.session_id
        WHERE r.id=%s AND status='running' AND a.expires_at>now()""", (rid,)).fetchone()
    if not row:
        abort(404)
    return row


@app.get("/internal/<uuid:rid>/input")
def job_input(rid):
    with db() as c:
        row=active_run(c,rid)
        row["runtime"]=catalog.worker_settings(row.pop("tool_settings"))
        row["files"]=c.execute("SELECT path FROM workspace_file WHERE storage_id=%s ORDER BY path",(row["storage_id"],)).fetchall()
        row["folders"]=[r["path"] for r in c.execute("SELECT path FROM workspace_folder WHERE storage_id=%s",(row["storage_id"],))]
        if row["dataset_id"]:
            row["legacy_path"]=c.execute("SELECT csv_text FROM dataset WHERE id=%s",(row["dataset_id"],)).fetchone()["csv_text"]
        return jsonify(row)


@app.route("/internal/<uuid:rid>/file",methods=["GET","PUT","DELETE"])
def worker_file(rid):
    path=valid_path(request.args["path"])
    with db() as c:
        storage=active_run(c,rid)["storage_id"]
        if request.method=="GET": return Response(file_bytes(c,storage,path),mimetype="application/octet-stream")
        data=request.get_data()
        blob=None
        if request.method=="PUT":
            blob=uuid4()
            blobs.put(storage,blob,data)
        c.execute("""INSERT INTO workspace_change VALUES (%s,%s,%s,%s)
            ON CONFLICT(run_id,path) DO UPDATE SET blob=excluded.blob,size_bytes=excluded.size_bytes""",(rid,path,blob,len(data)))
    return "",204


@app.post("/internal/<uuid:rid>/event")
def worker_event(rid):
    with db() as c:
        active_run(c,rid)
        event=request.get_json()
        if event.get("kind") not in ("text","tool","output","tool_error","failure") or not isinstance(event.get("body"),str): abort(400)
        if event["kind"]=="failure":
            c.execute("UPDATE analysis_run SET failure_reason=COALESCE(failure_reason,%s) WHERE id=%s",(event["body"][:512],rid))
            return "",204
        c.execute("INSERT INTO chat_event(run_id,kind,body) VALUES (%s,%s,%s)",(rid,event["kind"],event["body"][:16000]))
    return "",204


def interaction_metadata(c,rid,sid,value):
    meta={}
    if not isinstance(value,dict): return meta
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
            if blob and blob["blob"] and raster(blobs.read(sid,blob["blob"])):
                meta["images"].append({"path":path,"blob":str(blob["blob"])})
    return meta


@app.post("/internal/<uuid:rid>/result")
def result(rid):
    with db() as c:
        row = active_run(c,rid)
        body = request.get_json()
        report = body.get("report")
        if report is not None and not valid_report(report):
            abort(400)
        if not all(isinstance(body.get(k),str) and body[k] for k in ("answer","transcript")):
            abort(400)
        if report is None and answer_preview.REQUEST.search(row["prompt"]) and len(body["answer"].encode())<=500000:
            report=answer_preview.answer_report(body["answer"],row["prompt"],valid_report)
            if not report and not c.execute("SELECT 1 FROM run_preview WHERE run_id=%s AND kind IN ('markdown','image','html')",(rid,)).fetchone():
                c.execute("""INSERT INTO run_preview(run_id,path,kind,body) VALUES (%s,'응답 보고서.md','markdown',%s)
                    ON CONFLICT DO NOTHING""",(rid,body["answer"].encode()))
        # Stage results; controller commits the checkpoint only after the Job succeeds.
        meta=interaction_metadata(c,rid,row["storage_id"],body.get("interaction"))
        folders=body.get("folders")
        if folders is not None:
            if not isinstance(folders,list) or not all(isinstance(f,str) for f in folders): abort(400)
            folders=sorted({valid_path(f) for f in folders})
        c.execute("UPDATE analysis_run SET answer=%s,report=%s,interaction=%s,pending_folders=%s,pending_transcript=%s WHERE id=%s AND status='running' AND pending_transcript IS NULL", (body["answer"],Jsonb(report) if report else None,Jsonb(meta),Jsonb(folders) if folders is not None else None,body["transcript"],rid))
    return "",204


@app.route("/internal/<uuid:rid>/mcp/<server>",methods=["GET","POST","DELETE"])
def remote_mcp(rid,server):
    with db() as c:
        settings=active_run(c,rid)["tool_settings"]
        if server not in settings.get("servers",[]): abort(403)
        peer=catalog.entry(settings,catalog.servers,server)
        if not peer["config"].get("url"): abort(404)
    transport=mcp_sse if peer["config"].get("type")=="sse" else mcp_http
    return transport.relay(peer,rid,server)


@app.post("/internal/<uuid:rid>/a2a")
def ask_agent(rid):
    import requests
    body=request.get_json()
    if not isinstance(body,dict): abort(400)
    target=body.get("agent")
    message=body.get("message")
    with db() as c:
        settings=active_run(c,rid)["tool_settings"]
        if not isinstance(target,str) or target not in settings.get("agents",[]) : abort(403)
        if not isinstance(message,str) or not 0<len(message.strip())<=16000: abort(400)
        if not c.execute("UPDATE analysis_run SET model_calls=model_calls+1 WHERE id=%s AND model_calls<40 RETURNING id",(rid,)).fetchone(): abort(429)
    peer=catalog.entry(settings,catalog.agents,target)
    key=connections.credential(peer)
    headers={"Authorization":"Bearer "+key} if key else {}
    rpc_id=str(uuid4())
    rpc={"jsonrpc":"2.0","id":rpc_id,"method":"message/send","params":{
        "message":{"kind":"message","role":"user","messageId":str(uuid4()),"parts":[{"kind":"text","text":message}]},
        "configuration":{"blocking":True}}}
    try:
        with connections.post(peer,peer["url"],json=rpc,headers=headers,timeout=(5,50),stream=True) as upstream:
            if upstream.status_code!=200: abort(502)
            data=bytearray()
            for chunk in upstream.iter_content(16384):
                data.extend(chunk)
                if len(data)>512000: abort(502)
            response=json.loads(data)
    except (requests.RequestException, ValueError,OSError): abort(502)
    if not isinstance(response,dict) or response.get("id")!=rpc_id or not isinstance(response.get("result"),dict): abort(502)
    result=response["result"]
    status=result.get("status",{})
    if not isinstance(status,dict): abort(502)
    if result.get("kind")=="message":
        sources=[result]
    elif result.get("kind")=="task":
        artifacts=result.get("artifacts",[])
        if not isinstance(artifacts,list): abort(502)
        sources=[*artifacts,status.get("message",{})]
    else: abort(502)
    texts=[]
    for source in sources:
        if not isinstance(source,dict) or not isinstance(source.get("parts",[]),list): abort(502)
        texts.extend(part["text"] for part in source.get("parts",[]) if isinstance(part,dict)
                     and part.get("kind")=="text" and isinstance(part.get("text"),str))
    return jsonify(text="\n".join(texts)[:32000],state=status.get("state"))


@app.post("/internal/<uuid:rid>/v1/chat/completions")
def completions(rid):
    import requests
    from flask import Response, stream_with_context
    with db() as c:
        settings=active_run(c,rid)["tool_settings"]
        selected=catalog.model(settings)
        budget = c.execute("UPDATE analysis_run SET model_calls=model_calls+1 WHERE id=%s AND model_calls<40 RETURNING id", (rid,)).fetchone()
        if not budget:
            c.execute("UPDATE analysis_run SET failure_reason=%s WHERE id=%s",("모델 호출 한도(40회)에 도달했습니다. 요청을 나눠 주세요.",rid))
            return "",429
        c.execute("UPDATE analysis_run SET failure_reason=NULL WHERE id=%s",(rid,))
    body = request.get_json()
    body["model"] = selected[0]
    if settings.get("reasoning_effort"):
        body["reasoning_effort"]=settings["reasoning_effort"]
    endpoint=settings.get("connections",{}).get(settings.get("model"),{})
    headers={"Authorization":"Bearer "+selected[2]} if selected[2] else {}
    try: upstream=connections.post(endpoint,selected[1],headers=headers,json=body,stream=True,timeout=(10,180))
    except (requests.RequestException,OSError):
        reason="모델 서버에 연결하지 못했습니다. 엔드포인트와 네트워크를 확인하세요."
    else:
        reason=None
        if not upstream.ok:
            code=upstream.status_code
            upstream.close()
            hint={401:"인증 정보를 확인하세요.",403:"모델 접근 권한을 확인하세요.",429:"요청 한도나 잔여 사용량을 확인하세요.",
                  400:"모델의 입력 형식과 컨텍스트 한도를 확인하세요."}
            reason=f"모델 서버가 HTTP {code}을 반환했습니다. "+hint.get(code,"모델 연결 상태를 확인하세요.")
    if reason:
        with db() as c: c.execute("UPDATE analysis_run SET failure_reason=%s WHERE id=%s",(reason,rid))
        abort(502)
    def chunks():
        try:
            yield from upstream.iter_content(chunk_size=1024)
        finally:
            upstream.close()
    return Response(stream_with_context(chunks()),content_type=upstream.headers.get("Content-Type","application/json"))

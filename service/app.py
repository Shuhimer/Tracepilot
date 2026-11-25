import csv
import hashlib
import hmac
import io
import json
import os
from uuid import UUID, uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from flask import Flask, abort, g, jsonify, redirect, render_template, request, url_for
from werkzeug.security import check_password_hash

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 8 * 1024 * 1024
users = json.loads(os.environ["USERS_JSON"])


def db():
    return psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row)


def token(run):
    return hmac.new(os.environ["WORKER_SECRET"].encode(), str(run).encode(), hashlib.sha256).hexdigest()


@app.before_request
def authenticate():
    if request.path == "/health":
        return
    if request.path.startswith("/internal/"):
        # Every internal handler independently verifies a run-scoped credential.
        return
    auth = request.authorization
    if not auth or auth.type.lower() != "basic" or auth.username not in users or not check_password_hash(users[auth.username], auth.password or ""):
        return "로그인이 필요합니다", 401, {"WWW-Authenticate": 'Basic realm="Workspace", charset="UTF-8"'}
    g.owner = auth.username
    if request.method == "POST" and request.headers.get("Origin") != os.environ["PUBLIC_ORIGIN"]:
        abort(403)


@app.after_request
def headers(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Content-Security-Policy"] = "default-src 'self'; style-src 'unsafe-inline'; frame-ancestors 'none'; form-action 'self'"
    return response


@app.get("/health")
def health():
    return "ok"


@app.get("/")
def home():
    with db() as c:
        stores = c.execute("SELECT * FROM personal_storage WHERE owner_id=%s ORDER BY name", (g.owner,)).fetchall()
        files = c.execute("SELECT d.id,d.name,s.name AS storage FROM dataset d JOIN personal_storage s ON s.id=d.storage_id WHERE owner_id=%s ORDER BY d.name", (g.owner,)).fetchall()
        sessions = c.execute("SELECT a.id,d.name,a.expires_at FROM analysis_session a JOIN dataset d ON d.id=a.dataset_id WHERE owner_id=%s AND expires_at>now() ORDER BY expires_at DESC", (g.owner,)).fetchall()
        pubs = c.execute("SELECT id,report->>'title' AS title FROM publication WHERE owner_id=%s OR %s=ANY(readers)", (g.owner,g.owner)).fetchall()
    return render_template("home.html", stores=stores, files=files, sessions=sessions, pubs=pubs)


@app.post("/storage")
def storage():
    name = request.form["name"].strip()
    if not 0 < len(name) <= 100:
        abort(400)
    with db() as c:
        c.execute("INSERT INTO personal_storage(owner_id,name) VALUES (%s,%s)", (g.owner,name))
    return redirect("/")


@app.post("/storage/<uuid:sid>/files")
def upload(sid):
    source = request.files["file"]
    try:
        data = source.read().decode("utf-8-sig")
        if not next(csv.reader(io.StringIO(data)), []) or "\x00" in data:
            abort(400)
    except (UnicodeError,csv.Error):
        abort(400)
    with db() as c:
        if not c.execute("INSERT INTO dataset(storage_id,name,csv_text) SELECT id,%s,%s FROM personal_storage WHERE id=%s AND owner_id=%s RETURNING id", ((source.filename or "data.csv")[:150],data,sid,g.owner)).fetchone():
            abort(404)
    return redirect("/")


@app.post("/sessions")
def create_session():
    with db() as c:
        row = c.execute("INSERT INTO analysis_session(owner_id,storage_id,dataset_id) SELECT owner_id,s.id,d.id FROM dataset d JOIN personal_storage s ON s.id=d.storage_id WHERE d.id=%s AND owner_id=%s RETURNING id", (request.form["dataset"],g.owner)).fetchone()
        if not row:
            abort(404)
    return redirect(url_for("conversation", sid=row["id"]))


@app.get("/sessions/<uuid:sid>")
def conversation(sid):
    with db() as c:
        session = c.execute("SELECT a.*,d.name FROM analysis_session a JOIN dataset d ON d.id=a.dataset_id WHERE a.id=%s AND owner_id=%s AND expires_at>now()", (sid,g.owner)).fetchone()
        if not session:
            abort(404)
        runs = c.execute("SELECT id,prompt,answer,status,report FROM analysis_run WHERE session_id=%s ORDER BY created_at,id", (sid,)).fetchall()
    return render_template("session.html", session=session, runs=runs, key=uuid4())


@app.post("/sessions/<uuid:sid>")
def submit(sid):
    prompt = request.form["prompt"].strip()
    if not 0 < len(prompt) <= 16000:
        abort(400)
    try:
        with db() as c:
            c.execute("SELECT submit_analysis(%s,%s,%s,%s)", (g.owner,sid,UUID(request.form["key"]),prompt))
    except ValueError:
        abort(400)
    except psycopg.errors.RaiseException as exc:
        abort(409 if exc.diag.message_primary == "request key conflict" else 404)
    return redirect(url_for("conversation", sid=sid))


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
    row = c.execute("""SELECT r.prompt,a.transcript,d.csv_text,d.id AS dataset_id,a.id AS sid
        FROM analysis_run r JOIN analysis_session a ON a.id=r.session_id JOIN dataset d ON d.id=a.dataset_id
        WHERE r.id=%s AND status='running' AND a.expires_at>now()""", (rid,)).fetchone()
    if not row:
        abort(404)
    return row


@app.get("/internal/<uuid:rid>/input")
def job_input(rid):
    with db() as c:
        return jsonify(active_run(c,rid))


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
        # Stage results; controller commits the checkpoint only after the Job succeeds.
        c.execute("UPDATE analysis_run SET answer=%s,report=%s,pending_transcript=%s WHERE id=%s AND status='running' AND pending_transcript IS NULL", (body["answer"],Jsonb(report) if report else None,body["transcript"],rid))
    return "",204


def valid_report(report):
    return (isinstance(report,dict) and isinstance(report.get("title"),str)
            and isinstance(report.get("columns"),list) and 0 < len(report["columns"]) <= 50
            and all(isinstance(x,str) for x in report["columns"])
            and isinstance(report.get("rows"),list) and len(report["rows"]) <= 5000
            and all(isinstance(r,list) and len(r)==len(report["columns"])
                    and all(isinstance(x,(str,int,float,bool)) or x is None for x in r) for r in report["rows"]))

@app.post("/internal/<uuid:rid>/v1/chat/completions")
def completions(rid):
    import requests
    from flask import Response, stream_with_context
    with db() as c:
        active_run(c,rid)
        budget = c.execute("UPDATE analysis_run SET model_calls=model_calls+1 WHERE id=%s AND model_calls<40 RETURNING id", (rid,)).fetchone()
        if not budget:
            abort(429)
    body = request.get_json()
    body["model"] = os.environ["MODEL_ID"]
    upstream = requests.post(os.environ["MODEL_URL"], headers={"Authorization":"Bearer "+os.environ["MODEL_KEY"]}, json=body, stream=True, timeout=(10,180),allow_redirects=False)
    if not upstream.ok:
        upstream.close()
        abort(502)
    def chunks():
        try:
            yield from upstream.iter_content(chunk_size=1024)
        finally:
            upstream.close()
    return Response(stream_with_context(chunks()),content_type=upstream.headers.get("Content-Type","application/json"))

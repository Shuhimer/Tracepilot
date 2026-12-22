"""Opt-in actions on one workspace and bounded status streams."""
from collections import Counter
import json
import os
import re
from threading import Lock
import time
from uuid import UUID, uuid4

from flask import Response, abort, current_app, g, jsonify, request, stream_with_context
from psycopg.errors import InvalidParameterValue, RaiseException
from psycopg.types.json import Jsonb
from werkzeug.exceptions import HTTPException, TooManyRequests

from . import blobs, mcp_oauth, personal_tokens, run_rpc, schedules, system_settings
from .authorization import accessible_storage, audit, writable
from .db import db
from .file_limits import FILE_LIMIT, IO_CHUNK
from .files_routes import check_destination, valid_path
from .site_identity import ProviderUnavailable


def scope():
    # Never authorize writes using a site cookie, Basic or administrator status.
    if not personal_tokens.writable_api():
        abort(404)
    if not g.get("token_id"):
        abort(403)
    return g.token_storage


def recheck(c):
    """Check again after waiting for the workspace lock or receiving the upload."""
    if not c.execute("""SELECT 1 FROM personal_token WHERE id=%s AND owner_id=%s AND storage_id=%s
            AND expires_at>clock_timestamp() FOR SHARE""",
            (g.token_id, g.owner, g.token_storage)).fetchone():
        abort(401)


def payload(*fields):
    data = request.get_json()
    if not isinstance(data, dict) or set(data) != {"request_key", *fields}:
        abort(400)
    try:
        return UUID(str(data["request_key"])), data
    except ValueError:
        abort(400)


def status(c, rid, storage):
    capacity = system_settings.current_settings(c)["max_runtimes"]
    row = c.execute("""SELECT r.id,r.session_id,r.status,r.cancel_requested,
            CASE WHEN r.status='queued' THEN coalesce(usage_block_reason(a.owner_id,r.storage_id),CASE
            WHEN EXISTS (SELECT FROM analysis_run b WHERE b.storage_id=r.storage_id AND b.status='running')
                THEN 'workspace_busy'
            WHEN %s=0 THEN 'runtimes_paused'
            WHEN %s<=(SELECT count(*) FROM analysis_run WHERE status='running')+
             (SELECT count(*) FROM connection_probe WHERE status='running' AND kind IN ('runtime','servers'))
                THEN 'runtime_capacity'
            ELSE 'awaiting_admission' END) END AS wait_reason,
            r.started_at IS NOT NULL AS started,r.worker_started_at IS NOT NULL AS worker_ready,
            r.execution_started_at IS NOT NULL AS executing,r.finalizing_at IS NOT NULL AS finalizing
        FROM analysis_run r JOIN authorized_session a ON a.id=r.session_id
        WHERE r.id=%s AND a.owner_id=%s AND a.expires_at>now()
            AND NOT r.inherited AND NOT r.access_revoked AND (%s::uuid IS NULL OR r.storage_id=%s)""",
        (capacity,capacity,rid,g.owner,storage,storage)).fetchone()
    if not row:
        abort(404)
    return row


class Streams:
    """Each open stream occupies a web thread, so leave most threads to the browser."""

    def __init__(self):
        self.lock = Lock()
        self.open = Counter()

    def enter(self, token):
        value = os.getenv("TRACEPILOT_API_STREAMS", "")
        limit = int(value) if re.fullmatch(r"[1-9][0-9]{0,3}", value) else 3
        with self.lock:
            if self.open.total() >= limit or self.open[token] >= 2:
                raise TooManyRequests(retry_after=5)
            self.open[token] += 1

    def leave(self, token):
        with self.lock:
            self.open[token] -= 1
            self.open += Counter()


streams = Streams()


def outcome(c, rid, storage, replay):
    return jsonify(**status(c, rid, storage), replayed=replay), 200 if replay else 202


def init_app(app):
    @app.post("/api/v1/sessions")
    def api_chat():
        from .conversation_routes import selected_tools
        storage = scope()
        data = request.get_json()
        title = data.get("title") if isinstance(data, dict) else None
        if title is not None:
            if not isinstance(title, str) or not 1 <= len(title.strip()) <= 100 or not title.isprintable():
                abort(400)
            data.pop("title")
        key, _ = payload()
        with db() as c:
            accessible_storage(c, storage, analysis=True, lock=True)
            recheck(c)
            # The same connections and skills as a new chat in the browser.
            created = c.execute("""INSERT INTO analysis_session(id,owner_id,storage_id,title,tool_settings)
                VALUES (%s,%s,%s,%s,%s) ON CONFLICT (id) DO NOTHING RETURNING id""",
                (key,g.owner,storage,title and title.strip(),Jsonb(selected_tools(c,storage)))).fetchone()
            if not created and not c.execute("""SELECT 1 FROM authorized_session WHERE id=%s AND owner_id=%s
                    AND storage_id=%s AND expires_at>now()""",(key,g.owner,storage)).fetchone():
                abort(409)
            if created:
                audit(c,storage,"api_chat",str(key),token=str(g.token_id))
        return jsonify(id=key,replayed=not created),201 if created else 200

    @app.post("/api/v1/sessions/<uuid:sid>/runs")
    def api_submit(sid):
        storage = scope()
        key, data = payload("prompt")
        with db() as c:
            accessible_storage(c, storage, analysis=True, lock=True)
            recheck(c)
            chat = c.execute("""SELECT id,tool_settings FROM authorized_session WHERE id=%s AND owner_id=%s
                AND storage_id=%s AND expires_at>now() FOR UPDATE""", (sid,g.owner,storage)).fetchone()
            if not chat:
                abort(404)
            prompt = run_rpc.prompt(c,None,data["prompt"])
            replay = c.execute("SELECT 1 FROM analysis_run WHERE session_id=%s AND request_key=%s",
                                    (sid,key)).fetchone() is not None
            if not replay and mcp_oauth.needing_login(c,g.owner,chat["tool_settings"]):
                return jsonify(error="sign_in_required"),409
            try:
                rid = c.execute("SELECT submit_analysis(%s,%s,%s,%s) AS id",
                                (g.owner,sid,key,prompt)).fetchone()["id"]
            except InvalidParameterValue as exc:
                abort(403 if exc.diag.message_primary=="organization policy" else 400)
            except RaiseException as exc:
                abort(409 if exc.diag.message_primary=="request key conflict" else 404)
            if not replay:
                audit(c, storage, "api_run", str(rid), token=str(g.token_id))
            return outcome(c,rid,storage,replay)

    @app.post("/api/v1/workflows/<uuid:wid>/runs")
    def api_workflow(wid):
        storage = scope()
        key, _ = payload()
        with db() as c:
            accessible_storage(c, storage, analysis=True, lock=True)
            recheck(c)
            schedule = c.execute("""SELECT * FROM active_schedule WHERE session_id=%s
                AND owner_id=%s AND storage_id=%s FOR UPDATE""", (wid,g.owner,storage)).fetchone()
            if not schedule:
                abort(404)
            existing = c.execute("""SELECT run_id FROM workflow_request
                WHERE schedule_id=%s AND request_key=%s""", (wid,key)).fetchone()
            if existing:
                return outcome(c,existing["run_id"],storage,True)
            if not schedule["next_at"]:
                abort(409)
            rid = schedules.enqueue(c,schedule,manual=True)
            if not rid:
                # Commit the normal settings alert, preserving the schedule's pause.
                return jsonify(error="workflow_paused"),409
            c.execute("INSERT INTO workflow_request VALUES (%s,%s,%s)",(wid,key,rid))
            audit(c, storage, "api_workflow",str(rid),token=str(g.token_id),schedule=str(wid))
            return outcome(c,rid,storage,False)

    @app.post("/api/v1/runs/<uuid:rid>/cancel")
    def api_cancel(rid):
        storage = scope()
        with db() as c:
            accessible_storage(c, storage, analysis=True, lock=True)
            recheck(c)
            row = c.execute("""SELECT r.status,r.cancel_requested FROM analysis_run r
                JOIN authorized_session a ON a.id=r.session_id
                WHERE r.id=%s AND a.owner_id=%s AND a.expires_at>now() AND r.storage_id=%s
                    AND NOT r.inherited AND NOT r.access_revoked FOR UPDATE OF r""",
                (rid,g.owner,storage)).fetchone()
            if not row:
                abort(404)
            if row["status"] in ("queued","running") and not row["cancel_requested"]:
                c.execute("""UPDATE analysis_run SET cancel_requested=true,
                          status=CASE WHEN status='queued' THEN 'canceled' ELSE status END WHERE id=%s""", (rid,))
                audit(c,storage,"api_cancel",str(rid),token=str(g.token_id))
            return jsonify(status(c,rid,storage))

    @app.post("/api/v1/files")
    def api_upload():
        storage = scope()
        request.max_content_length = FILE_LIMIT+IO_CHUNK
        if len(request.files.getlist("file"))!=1 or set(request.files)!={"file"} or request.form:
            abort(400)
        source = request.files["file"]
        path = valid_path(source.filename)
        size = source.stream.seek(0,os.SEEK_END)
        if size>FILE_LIMIT:
            abort(413)
        source.stream.seek(0)
        with db() as c:
            writable(c, storage, lock=False)
            check_destination(c,storage,path)
        blob = uuid4()
        blobs.put(storage,blob,source.stream)
        try:
            if not personal_tokens.active(g.owner):
                abort(401)
            with db() as c:
                writable(c,storage)
                recheck(c)
                check_destination(c,storage,path)
                c.execute("INSERT INTO workspace_blob_name VALUES (%s,%s,%s)",(storage,blob,path))
                c.execute("INSERT INTO workspace_file VALUES (%s,%s,%s,NULL,%s)",(storage,path,blob,size))
                audit(c,storage,"api_upload",str(blob),token=str(g.token_id),size=size)
        except Exception:
            try:
                blobs.remove(storage,blob)
            except Exception:
                current_app.logger.exception("Failed to remove unrecorded API upload in %s", storage)
            raise
        return jsonify(path=path,size_bytes=size),201

    @app.get("/api/v1/runs/<uuid:rid>/events")
    def api_run_events(rid):
        if not personal_tokens.enabled():
            abort(404)
        if not g.get("token_id"):
            abort(403)
        with db() as c:
            initial = status(c,rid,g.token_storage)
        token = g.token_id
        streams.enter(token)

        @stream_with_context
        def events():
            # Short streams avoid monopolizing a synchronous web worker. Reconnect
            # for a fresh snapshot while active. Never stream raw chat output.
            previous = None
            row = initial
            for index in range(5):
                if index:
                    time.sleep(2)
                    try:
                        if not personal_tokens.active(g.owner):
                            return
                        with db() as c:
                            recheck(c)
                            row = status(c,rid,g.token_storage)
                    except (HTTPException,ProviderUnavailable):
                        return
                if row!=previous:
                    yield "retry: 2000\nevent: status\ndata: "+json.dumps(row, default=str)+"\n\n"
                    previous = row
                else:
                    yield ": keepalive\n\n"
                if row["status"] not in ("running","queued"):
                    return
        response = Response(events(),mimetype="text/event-stream",headers={"X-Accel-Buffering":"no"})
        # Runs even when the client leaves before the first event.
        response.call_on_close(lambda: streams.leave(token))
        return response

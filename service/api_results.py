"""Owner-only results, scoped to the active credential and the current workspace membership."""
from pathlib import PurePosixPath
from uuid import UUID

from botocore.exceptions import ClientError
from flask import abort, g, jsonify, request, url_for

from .authorization import PUBLISHER_ACTIVE
from .files_routes import file_response, open_manifest_file, valid_path


def page():
    try:
        limit = int(request.args.get("limit", "50"))
    except ValueError:
        abort(400)
    if not 1 <= limit <= 100:
        abort(400)
    return limit


def result_workspace(c, rid):
    # Lock workspace before resolving the immutable output identity against the current path.
    storage = c.execute("""SELECT s.id FROM personal_storage s JOIN analysis_run r ON r.storage_id=s.id
         JOIN analysis_session a ON a.id=r.session_id WHERE r.id=%s AND a.owner_id=%s
         AND s.id=coalesce(%s::uuid,s.id) FOR SHARE OF s""",
         (rid, g.owner, g.get("token_storage"))).fetchone()
    if not storage or not c.execute("""SELECT 1 FROM analysis_run r
         JOIN authorized_session a ON a.id=r.session_id WHERE r.id=%s AND a.owner_id=%s
         AND NOT r.inherited AND NOT r.access_revoked AND r.status='succeeded'
         AND a.expires_at>clock_timestamp()""", (rid, g.owner)).fetchone():
        abort(404)
    return storage["id"]


def init_app(app, db, enabled):
    @app.get("/api/v1/runs/<uuid:rid>/answer")
    def api_answer(rid):
        enabled()
        with db() as c:
            row = c.execute("""SELECT r.id,r.session_id,r.status,r.answer,r.failure_reason,r.interaction,r.finished_at
                FROM analysis_run r JOIN authorized_session a ON a.id=r.session_id
                WHERE r.id=%s AND a.owner_id=%s AND a.expires_at>now() AND NOT r.inherited AND NOT r.access_revoked
                    AND r.storage_id=coalesce(%s::uuid,r.storage_id)""", (rid, g.owner, g.get("token_storage"))).fetchone()
        if not row:
            abort(404)
        asked = row.pop("interaction") or {}
        finished = row["status"] not in ("queued", "running")
        row["answer"] = row["answer"] if finished else None
        row["question"] = ({"text": asked["question"], "options": asked.get("options") or []}
                           if finished and asked.get("question") else None)
        row["finished_at"] = row["finished_at"].isoformat() if row["finished_at"] else None
        return jsonify(row)

    @app.get("/api/v1/runs/<uuid:rid>/files")
    def api_files(rid):
        enabled()
        limit = page()
        after = request.args.get("after", "")
        if after:
            valid_path(after)
        with db() as c:
            sid = result_workspace(c, rid)
            rows = c.execute("""SELECT d.path,d.action,d.size_bytes,
                CASE WHEN d.blob IS NULL AND f.path IS NULL THEN 'deleted'
                     WHEN f.path IS NULL THEN 'missing'
                     WHEN d.blob=f.blob THEN 'current' ELSE 'changed' END AS state
                FROM run_output_file d LEFT JOIN workspace_file f ON f.storage_id=%s AND f.path=d.path
                WHERE d.run_id=%s AND d.path>%s ORDER BY d.path LIMIT %s""", (sid,rid,after,limit+1)).fetchall()
        for item in rows[:limit]:
            item["url"] = (url_for("api_download", rid=rid, path=item["path"])
                           if item["state"] == "current" else None)
        return jsonify(items=rows[:limit], next_after=rows[limit-1]["path"] if len(rows)>limit else None)

    @app.get("/api/v1/runs/<uuid:rid>/files/download")
    def api_download(rid):
        enabled()
        path = valid_path(request.args["path"])
        with db() as c:
            sid = result_workspace(c, rid)
            row = c.execute("""SELECT d.blob,f.blob AS current_blob FROM run_output_file d
                LEFT JOIN workspace_file f ON f.storage_id=%s AND f.path=d.path
                WHERE d.run_id=%s AND d.path=%s AND d.blob IS NOT NULL""", (sid,rid,path)).fetchone()
            if not row:
                abort(404)
            if row["blob"] != row["current_blob"]:
                abort(409)
            try:
                return file_response(open_manifest_file(sid, row), name=PurePosixPath(path).name)
            except FileNotFoundError:
                abort(404)
            except ClientError as error:
                if error.response.get("Error",{}).get("Code") in ("NoSuchKey","404"):
                    abort(404)
                raise

    @app.get("/api/v1/publications")
    @app.get("/api/v1/publications/<uuid:pid>")
    def api_publications(pid=None):
        enabled()
        limit = page()
        try:
            after = UUID(request.args["after"]) if "after" in request.args else UUID(int=0)
        except ValueError:
            abort(400)
        fields = "p.report" if pid else "p.report->>'title' AS title"
        query = f"""SELECT p.id,p.storage_id AS workspace_id,{fields} FROM publication p
            WHERE p.owner_id=%s AND p.storage_id=coalesce(%s::uuid,p.storage_id) AND {PUBLISHER_ACTIVE}"""
        params = (g.owner, g.get("token_storage"))
        with db() as c:
            if pid:
                row = c.execute(query+" AND p.id=%s", (*params,pid)).fetchone()
                if not row:
                    abort(404)
                return jsonify(row)
            rows = c.execute(query+" AND p.id>%s ORDER BY p.id LIMIT %s", (*params,after,limit+1)).fetchall()
        return jsonify(items=rows[:limit], next_after=rows[limit-1]["id"] if len(rows)>limit else None)

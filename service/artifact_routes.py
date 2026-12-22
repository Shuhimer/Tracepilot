from .i18n import tr
from . import blobs, run_revert, run_files
from .authorization import EDITORS, READABLE_SESSION, accessible_storage, audit, authorized_file_run, readable_params, record_workspace_access, writable
from .files_routes import directory_profiles, file_response, image_response, valid_path
from .db import db
from .review import compare_reports
from .report_schema import parse_report_json
from urllib.parse import urlsplit, unquote
from pathlib import PurePosixPath
from flask import abort, g, redirect, render_template, request, url_for
import mistune
import nh3


def preview_items(run,rows):
    items=[]
    rid=run["id"]
    if run["status"]=="succeeded":
        if run["report"]:
            items.append(dict(label=run["report"]["title"],kind="report",path="report.json",url=url_for("preview_content",rid=rid,path="report.json")))
        for index,image in enumerate((run["interaction"] or {}).get("images",[])):
            items.append(dict(label=image["path"],kind="image",path=image["path"],url=url_for("chat_image",rid=rid,index=index)))
    if run["status"] in ("running","succeeded") and not run["cancel_requested"]:
        for row in rows:
            if items and any(item["path"]==row["path"] for item in items): continue
            items.append(dict(label=row["path"],kind=row["kind"],path=row["path"],url=url_for("preview_content",rid=rid,path=row["path"],v=row["revision"])))
    if "html" in run["prompt"].lower():
        items.sort(key=lambda item:item["kind"]!="html")
    return items


def run_file_details(rid):
    with db() as c:
        run=authorized_file_run(c,rid)
        baseline=c.execute("""SELECT id,created_at,input_manifest_captured FROM analysis_run
            WHERE session_id=%s AND status='succeeded' AND (created_at,id)<(%s,%s)
            ORDER BY created_at DESC,id DESC LIMIT 1""",(run["session_id"],run["created_at"],rid)).fetchone()
        inputs=run_files.inputs(c,run,baseline) if run["input_manifest_captured"] else []
        outputs=run_files.outputs(c,[rid],run["storage_id"]).get(rid,[]) if run["status"] in ("succeeded","failed") else []
        preview_rows=c.execute("SELECT path,kind,revision FROM run_preview WHERE run_id=%s ORDER BY path",(rid,)).fetchall()
        previews=preview_items(run,preview_rows)
        store=accessible_storage(c,run["storage_id"])
        restore=run_revert.plan(c,rid,run["storage_id"]) if store["role"] in EDITORS and outputs else []
        skills=c.execute("SELECT tool_settings->'skill_snapshot' AS s FROM analysis_run WHERE id=%s",(rid,)).fetchone()["s"] or []
        used={row["name"] for row in c.execute("SELECT name FROM skill_use WHERE run_id=%s",(rid,))}
        record_workspace_access(c,store)
    result={key:request.args.get(key,type=int) for key in ("restored","skipped")} if "restored" in request.args else None
    return render_template("run_files.html",run=run,baseline=baseline,inputs=inputs,outputs=outputs,previews=previews,
                           restore=restore,restore_result=result,run_skills=skills,used_skills=used)


def restore_run_files(rid):
    """Undo a succeeded run's file changes that nobody has changed since."""
    with db() as c:
        row=c.execute("""SELECT r.storage_id FROM analysis_run r JOIN authorized_session a ON a.id=r.session_id
            WHERE r.id=%s AND """+READABLE_SESSION+""" AND a.expires_at>clock_timestamp()""",(rid,*readable_params())).fetchone()
        if not row: abort(404)
        # Take the write lock first; editors only, and never while a run is working on the files.
        writable(c,row["storage_id"])
        run=authorized_file_run(c,rid)
        if run["status"] not in ("succeeded","failed"): abort(404)
        selected=set(request.form.getlist("path")) if request.form else None
        steps=run_revert.plan(c,rid,run["storage_id"],selected=selected)
        restored=run_revert.apply(c,run["storage_id"],steps)
        if restored:
            audit(c,run["storage_id"],"files_restored",str(rid),restored=restored,skipped=len(steps)-restored)
    return redirect(url_for("run_file_details",rid=rid,restored=restored,skipped=len(steps)-restored),code=303)


def run_file_download(rid):
    from botocore.exceptions import ClientError

    path=valid_path(request.args["path"])
    with db() as c:
        run=authorized_file_run(c,rid)
        if run["status"] not in ("succeeded","failed"): abort(404)
        row=c.execute("""SELECT d.blob,f.blob AS current_blob FROM run_output_file d LEFT JOIN workspace_file f
            ON f.storage_id=%s AND f.path=d.path WHERE d.run_id=%s AND d.path=%s AND d.blob IS NOT NULL""",
            (run["storage_id"],rid,path)).fetchone()
        if not row: abort(404)
        if row["blob"]!=row["current_blob"]:
            abort(409,description=tr("This file version is no longer at its workspace path."))
        try:
            opened=blobs.open_blob(run["storage_id"],row["blob"])
        except FileNotFoundError:
            abort(404,description=tr("This file version is unavailable."))
        except ClientError as error:
            if error.response.get("Error",{}).get("Code") in ("NoSuchKey","404"):
                abort(404,description=tr("This file version is unavailable."))
            raise
        response=file_response(opened,name=PurePosixPath(path).name)
        record_workspace_access(c,accessible_storage(c,run["storage_id"]))
        return response


def preview_content(rid):
    path=valid_path(request.args["path"])
    with db() as c:
        run=c.execute("""SELECT r.session_id,r.status,r.report,a.owner_id=%s AND NOT r.inherited AS can_publish FROM analysis_run r JOIN authorized_session a ON a.id=r.session_id
            WHERE r.id=%s AND """+READABLE_SESSION+""" AND a.expires_at>now() AND NOT r.cancel_requested AND r.status IN ('running','succeeded')""",(g.owner,rid,*readable_params())).fetchone()
        if not run: abort(404)
        if path=="report.json" and run["status"]=="succeeded" and run["report"]:
            pub=c.execute("SELECT report,readers FROM publication WHERE source_session=%s AND owner_id=%s",(run["session_id"],g.owner)).fetchone()
            readers=pub["readers"] if pub else []
            reader_users=[{"id": item.id, "name": item.name, "department": item.department}
                          for item in directory_profiles(readers)] if run["can_publish"] else []
            return render_template("review.html",rid=rid,can_publish=run["can_publish"],report=run["report"],readers=readers,reader_users=reader_users,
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
        if row["kind"]=="report": return render_template("table.html",report=parse_report_json(data))
        return render_template("markdown.html",content=markdown_preview(data.decode("utf-8")))


class DocumentRenderer(mistune.HTMLRenderer):
    def image(self,text,url,title=None):
        return text

    def link(self,text,url,title=None):
        return text


markdown_preview=mistune.create_markdown(renderer=DocumentRenderer(escape=True),plugins=["table","strikethrough"])


def guide_markdown(source):
    """Render bundled guide text with the same escaping as document previews."""
    from markupsafe import Markup
    return Markup(markdown_preview(str(source)))


def chat_markdown(value,sid):
    from markupsafe import Markup
    class ChatRenderer(mistune.HTMLRenderer):
        def image(self,text,url,title=None):
            try: parsed=urlsplit(url)
            except ValueError: return text
            path=unquote(parsed.path).removeprefix("./")
            if parsed.scheme or parsed.netloc or any(part in ("",".","..") for part in path.split("/")):
                return text
            return super().image(text,url_for("files.preview",sid=sid,path=path),title)
        def link(self,text,url,title=None):
            if not url.lower().startswith(("https://","http://")): return text
            return super().link(text,url,title)
    return Markup(mistune.create_markdown(renderer=ChatRenderer(escape=True),plugins=["table","strikethrough"])(value))


def init_app(app):
    from .artifact_history import history, reuse
    app.get("/runs/<uuid:rid>/files/history",endpoint="artifact_history")(history)
    app.post("/runs/<uuid:rid>/files/reuse",endpoint="reuse_artifact")(reuse)
    app.get("/runs/<uuid:rid>/files")(run_file_details)
    app.post("/runs/<uuid:rid>/files/restore")(restore_run_files)
    app.get("/runs/<uuid:rid>/files/download")(run_file_download)
    app.get("/runs/<uuid:rid>/preview")(preview_content)
    app.template_filter("guide_markdown")(guide_markdown)
    app.template_filter("chat_markdown")(chat_markdown)

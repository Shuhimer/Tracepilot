"""Reviewed, immutable skill releases and run instructions."""
from flask import abort, g, redirect, render_template, request, url_for

from .authorization import accessible_storage, require_site_admin
from . import catalog
from .db import db
from .i18n import tr


def instructions(c, session):
    return c.execute("""SELECT p.body AS personal, w.body AS project FROM analysis_session a
        LEFT JOIN personal_instruction p ON p.owner_id=a.owner_id
        LEFT JOIN project_preference w ON w.storage_id=a.storage_id WHERE a.id=%s""",
        (session,)).fetchone()


def text_field():
    value = request.form["instructions"].strip()
    if len(value) > 3000 or "\x00" in value:
        abort(400)
    return value


def init_app(app):
    @app.route("/storage/<uuid:sid>/preferences", methods=["GET","POST"])
    def project_preferences(sid):
        with db() as c:
            store = accessible_storage(c, sid, lock=request.method=="POST", owner_only=True)
            profiles = c.execute("""SELECT id,name FROM runtime_profile p WHERE NOT restricted OR EXISTS (
                SELECT FROM runtime_profile_workspace w WHERE w.storage_id=%s AND w.profile_id=p.id)
                ORDER BY name""", (sid,)).fetchall()
            options = catalog.project_connections(c, sid)
            if request.method == "POST":
                chosen = None
                if request.form.get("connection_policy") == "project":
                    chosen = sorted(set(request.form.getlist("connections")))
                    if not options.keys() >= set(chosen):
                        abort(400)
                profile = request.form.get("profile") or None
                if profile and profile not in {p["id"] for p in profiles}:
                    abort(400)
                c.execute("""INSERT INTO project_preference(storage_id,body,profile,connections) VALUES (%s,%s,%s,%s)
                    ON CONFLICT(storage_id) DO UPDATE SET body=excluded.body, profile=excluded.profile,
                        connections=excluded.connections""", (sid, text_field(), profile, chosen))
                return redirect(url_for("files.explore", sid=sid),303)
            prefs = c.execute("SELECT * FROM project_preference WHERE storage_id=%s",(sid,)).fetchone()
        return render_template("project_preferences.html", store=store, profiles=profiles, prefs=prefs, options=options)

    @app.route("/admin/skills",methods=["GET","POST"])
    def review_skills():
        require_site_admin()
        with db() as c:
            if request.method == "POST":
                action=request.form["action"]
                if action not in ("approve","close"):
                    abort(400)
                c.execute("SELECT pg_advisory_xact_lock(51983429)")
                row=c.execute("SELECT * FROM skill_release WHERE id::text=%s AND state<>'closed' FOR UPDATE",
                              (request.form["release"],)).fetchone()
                if not row:
                    abort(404)
                if action=="approve":
                    if row["state"]!="pending" or row["author"]==g.owner:
                        abort(403)
                    c.execute("""UPDATE skill_release SET state='closed' WHERE name=%s AND state='approved'""",
                              (row["name"],))
                c.execute("""UPDATE skill_release SET state=%s, reviewer=%s, reviewed_at=now() WHERE id=%s""",
                          ("approved" if action=="approve" else "closed", g.owner,row["id"]))
                return redirect(url_for("review_skills"),303)
            rows=c.execute("SELECT * FROM skill_release WHERE state<>'closed' ORDER BY requested_at DESC").fetchall()
        return render_template("library.html", releases=rows, reviewing=True)

    @app.route("/settings/library", methods=["GET","POST"])
    def skill_library():
        with db() as c:
            if request.method=="POST":
                action=request.form["action"]
                if action=="instructions":
                    c.execute("""INSERT INTO personal_instruction VALUES (%s,%s)
                        ON CONFLICT(owner_id) DO UPDATE SET body=excluded.body""",(g.owner,text_field()))
                elif action=="propose":
                    if not c.execute("""INSERT INTO skill_release(author,name,description,body)
                        SELECT owner_id,name,description,body FROM personal_skill WHERE owner_id=%s AND name=%s
                        ON CONFLICT DO NOTHING RETURNING id""",(g.owner,request.form["name"])).fetchone():
                        abort(409, description=tr("A review is already pending for this skill."))
                elif action=="install":
                    if not c.execute("""INSERT INTO personal_skill(owner_id,name,description,body,enabled)
                        SELECT %s,name,description,body,false FROM skill_release WHERE id::text=%s AND state='approved'
                        ON CONFLICT DO NOTHING RETURNING name""",(g.owner,request.form["release"])).fetchone():
                        abort(409, description=tr("A skill with this name already exists."))
                    return redirect(url_for("manage_skills"),303)
                else:
                    abort(400)
                return redirect(url_for("skill_library"),303)
            rows=c.execute("""SELECT r.*,EXISTS(SELECT FROM personal_skill s WHERE s.owner_id=%s
                AND s.name=r.name) AS installed FROM skill_release r WHERE state='approved'
                OR (state='pending' AND author=%s) ORDER BY name""",(g.owner,g.owner)).fetchall()
            prefs=c.execute("SELECT * FROM personal_instruction WHERE owner_id=%s",(g.owner,)).fetchone()
            skills=c.execute("SELECT name FROM personal_skill WHERE owner_id=%s ORDER BY name",(g.owner,)).fetchall()
        return render_template("library.html",releases=rows,prefs=prefs,skills=skills,reviewing=False)

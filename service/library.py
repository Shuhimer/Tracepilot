"""Personal and project instructions for runs."""
from flask import abort, g, redirect, render_template, request, url_for

from .authorization import accessible_storage
from . import catalog
from .db import db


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

    @app.post("/settings/instructions")
    def personal_instructions():
        with db() as c:
            c.execute("""INSERT INTO personal_instruction VALUES (%s,%s)
                ON CONFLICT(owner_id) DO UPDATE SET body=excluded.body""", (g.owner, text_field()))
        return redirect(url_for("skill_library"), 303)

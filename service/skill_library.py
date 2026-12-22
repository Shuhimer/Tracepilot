"""Reviewed skill versions: proposals, decisions, installed copies and usage."""
from flask import abort, g, redirect, render_template, request, url_for
from psycopg.types.json import Jsonb

from . import skill_files, skill_trials, user_skills
from .authorization import require_site_admin
from .db import db
from .i18n import tr


def note_field(name):
    value = request.form.get(name, "").strip()
    if len(value) > 500 or "\0" in value:
        abort(400)
    return value


def current_version(c, name):
    return c.execute("SELECT * FROM skill_release WHERE name=%s AND state='approved'", (name,)).fetchone()


def add_updates(c, skills):
    """Offer the newest approved version for installed copies."""
    for skill in skills:
        skill["newer"] = None
    linked = {skill["name"]: skill for skill in skills if not skill["builtin"] and not skill["project"]}
    for row in c.execute("""SELECT n.*,r.id AS source_id,r.version AS source_version,
            (r.title,r.description,r.body,r.bundle) IS DISTINCT FROM (s.title,s.description,s.body,s.bundle) AS edited
            FROM personal_skill s JOIN skill_release r ON r.id=s.release_id
            JOIN skill_release n ON n.name=r.name AND n.state='approved' AND n.version>r.version
            WHERE s.owner_id=%s AND s.name=ANY(%s)""", (g.owner, list(linked))).fetchall():
        skill = linked[row["name"]]
        skill["newer"] = {**row, "diff": skill_files.difference(c, skill, row), "digest": user_skills.revision(skill)}


def update_copy(c, name, release, digest):
    """Replace the copy that the user compared, never a later edit."""
    saved = c.execute("SELECT * FROM personal_skill WHERE owner_id=%s AND name=%s FOR UPDATE", (g.owner, name)).fetchone()
    if not saved:
        abort(404)
    if user_skills.revision(saved) != digest:
        abort(409, description=tr("This skill changed after the comparison was shown. Reload the page."))
    if not c.execute("""UPDATE personal_skill s SET title=r.title,description=r.description,body=r.body,bundle=r.bundle,release_id=r.id
            FROM skill_release r WHERE s.owner_id=%s AND s.name=%s AND r.name=s.name AND r.id::text=%s AND r.state='approved'
            RETURNING s.name""", (g.owner, name, release)).fetchone():
        abort(409, description=tr("This version is no longer the current one. Reload the page."))


def install(c, release, allowed="r.state='approved'", params=()):
    if not c.execute(f"""INSERT INTO personal_skill(owner_id,name,title,description,body,bundle,release_id,enabled)
            SELECT %s,r.name,r.title,r.description,r.body,r.bundle,r.id,false FROM skill_release r
            WHERE r.id::text=%s AND {allowed} ON CONFLICT DO NOTHING RETURNING name""", (g.owner, release, *params)).fetchone():
        abort(409, description=tr("A skill with this name already exists."))


def unread_reviews(c, owner):
    return c.execute("""SELECT id,name,title,version,state,reason,reviewer,reviewed_at FROM skill_release WHERE author=%s
        AND notice_read_at IS NULL AND state IN ('approved','rejected','withdrawn') ORDER BY reviewed_at DESC""", (owner,)).fetchall()


def add_details(c, releases):
    """Files, usage and the difference from the version each release replaced."""
    names = [row["name"] for row in releases]
    history = {}
    for row in c.execute("""SELECT r.*,count(u.run_id) AS runs,count(DISTINCT a.owner_id) AS people,
            count(u.run_id) FILTER (WHERE x.status='failed') AS failed
            FROM skill_release r LEFT JOIN skill_use u ON u.release_id=r.id LEFT JOIN analysis_run x ON x.id=u.run_id
            LEFT JOIN analysis_session a ON a.id=x.session_id
            WHERE r.name=ANY(%s) AND r.version IS NOT NULL GROUP BY r.id ORDER BY r.version DESC""", (names,)):
        history.setdefault(row["name"], []).append(row)
    for row in releases:
        versions = history.get(row["name"], [])
        row["files"] = skill_files.listing(c, row["bundle"])
        row["versions"] = versions
        for index, version in enumerate(versions):
            older = versions[index + 1] if index + 1 < len(versions) else None
            version["diff"] = skill_files.difference(c, older, version) if older else ""
        row["usage"] = next((version for version in versions if version["id"] == row["id"]), None)
        approved = next((version for version in versions if version["state"] == "approved"), None)
        row["diff"] = skill_files.difference(c, approved, row) if row["state"] == "pending" and approved else ""


def init_app(app):
    skill_files.init_app(app)
    skill_trials.init_app(app)

    @app.route("/admin/skills", methods=["GET", "POST"])
    def review_skills():
        require_site_admin()
        with db() as c:
            if request.method == "POST":
                action = request.form["action"]
                if action not in ("approve", "reject", "withdraw"):
                    abort(400)
                reason = note_field("reason")
                c.execute("SELECT pg_advisory_xact_lock(51983429)")
                row = c.execute("SELECT * FROM skill_release WHERE id::text=%s AND state IN ('pending','approved') FOR UPDATE",
                                (request.form["release"],)).fetchone()
                if not row:
                    abort(404)
                if row["state"] != ("approved" if action == "withdraw" else "pending"):
                    abort(409)
                if action == "approve" and row["author"] == g.owner:
                    abort(403)
                if action != "approve" and not reason:
                    abort(400, description=tr("Enter a reason for the author."))
                if action == "approve":
                    c.execute("UPDATE skill_release SET state='closed' WHERE name=%s AND state='approved'", (row["name"],))
                c.execute("""UPDATE skill_release SET state=%s,reviewer=%s,reviewed_at=now(),reason=%s,notice_read_at=NULL,
                    version=CASE WHEN %s THEN (SELECT coalesce(max(version),0)+1 FROM skill_release WHERE name=%s) ELSE version END
                    WHERE id=%s""", ({"approve": "approved", "reject": "rejected", "withdraw": "withdrawn"}[action], g.owner,
                                     reason, action == "approve", row["name"], row["id"]))
                return redirect(url_for("review_skills"), 303)
            rows = c.execute("SELECT * FROM skill_release WHERE state IN ('pending','approved') ORDER BY state DESC,requested_at DESC").fetchall()
            add_details(c, rows)
        return render_template("library.html", releases=rows, reviewing=True)

    @app.route("/settings/library", methods=["GET", "POST"])
    def skill_library():
        with db() as c:
            if request.method == "POST":
                action = request.form["action"]
                if action == "propose":
                    trial = skill_trials.summary(c, g.owner, request.form["name"], request.form.get("trial"))
                    if not c.execute("""INSERT INTO skill_release(author,name,title,description,body,bundle,note,trial)
                        SELECT owner_id,name,title,description,body,bundle,%s,%s FROM personal_skill WHERE owner_id=%s AND name=%s
                        ON CONFLICT DO NOTHING RETURNING id""",
                        (note_field("note"), Jsonb(trial) if trial else None, g.owner, request.form["name"])).fetchone():
                        abort(409, description=tr("A review is already pending for this skill."))
                elif action == "cancel":
                    if not c.execute("""UPDATE skill_release SET state='closed' WHERE id::text=%s AND author=%s
                            AND state='pending' RETURNING id""", (request.form["release"], g.owner)).fetchone():
                        abort(404)
                elif action == "install":
                    install(c, request.form["release"])
                    return redirect(url_for("manage_skills"), 303)
                else:
                    abort(400)
                return redirect(url_for("skill_library"), 303)
            rows = c.execute("""SELECT r.*,EXISTS(SELECT FROM personal_skill s WHERE s.owner_id=%s
                AND s.name=r.name) AS installed FROM skill_release r WHERE state='approved'
                OR (state='pending' AND author=%s) ORDER BY name""", (g.owner, g.owner)).fetchall()
            add_details(c, rows)
            reviews = c.execute("""SELECT * FROM skill_release WHERE author=%s AND state IN ('rejected','withdrawn')
                ORDER BY reviewed_at DESC LIMIT 20""", (g.owner,)).fetchall()
            c.execute("""UPDATE skill_release SET notice_read_at=now() WHERE author=%s AND notice_read_at IS NULL
                AND state IN ('approved','rejected','withdrawn')""", (g.owner,))
            prefs = c.execute("SELECT * FROM personal_instruction WHERE owner_id=%s", (g.owner,)).fetchone()
            skills = c.execute("SELECT * FROM personal_skill WHERE owner_id=%s ORDER BY name", (g.owner,)).fetchall()
            for skill in skills:
                skill["trials"] = skill_trials.usable(c, g.owner, skill)
        return render_template("library.html", releases=rows, prefs=prefs, skills=skills, reviews=reviews, reviewing=False)

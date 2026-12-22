"""Try a personal skill: the same request with and without it, in two chats."""
from uuid import uuid4

from flask import abort, g, redirect, render_template, request, url_for
from psycopg.types.json import Jsonb

from . import quality, run_modes, user_skills
from .authorization import accessible_storage
from .db import db
from .i18n import get_language, tr


def results(c, trial):
    """Both answers of a trial that belongs to the caller."""
    sides = []
    for key in ("without_session", "with_session"):
        sides.append(c.execute("""SELECT r.id,r.session_id,r.status,r.answer,r.failure_reason,
            extract(epoch FROM r.finished_at-r.started_at)::integer AS seconds,
            (SELECT count(*) FROM model_call_usage u WHERE u.run_id=r.id) AS calls,
            (SELECT sum(coalesce(prompt_tokens,0)+coalesce(output_tokens,0)) FROM model_call_usage u WHERE u.run_id=r.id) AS tokens,
            EXISTS(SELECT FROM skill_use u WHERE u.run_id=r.id AND u.name=%s) AS used
            FROM analysis_run r JOIN authorized_session a ON a.id=r.session_id WHERE a.id=%s AND a.owner_id=%s AND a.expires_at>now()
            ORDER BY r.created_at LIMIT 1""", (trial["name"], trial[key], trial["owner_id"])).fetchone())
        side = sides[-1]
        if side and trial["expected"] and side["status"] == "succeeded":
            side["correct"] = not quality.grade(trial["expected"], side["answer"])
    return sides


def usable(c, owner, skill):
    """Finished trials of exactly this content can accompany a proposal."""
    rows = c.execute("SELECT * FROM skill_trial WHERE owner_id=%s AND name=%s AND revision=%s ORDER BY created_at DESC LIMIT 10",
                     (owner, skill["name"], user_skills.revision(skill))).fetchall()
    return [row for row in rows if all(side and side["status"] in ("succeeded", "failed") for side in results(c, row))]


def summary(c, owner, name, trial_id):
    """Copy the text that the author chose to show reviewers; it no longer depends on the chats."""
    if not trial_id:
        return None
    skill = c.execute("SELECT * FROM personal_skill WHERE owner_id=%s AND name=%s", (owner, name)).fetchone()
    trial = next((row for row in usable(c, owner, skill) if str(row["id"]) == trial_id), None) if skill else None
    if not trial:
        abort(409, description=tr("This trial does not match the current skill. Run it again."))
    keys = ("status", "answer", "failure_reason", "seconds", "calls", "used", "correct")
    return {"prompt": trial["prompt"], "sides": [
        {**{key: side.get(key) for key in keys}, "answer": (side["answer"] or "")[:20000]} for side in results(c, trial)]}


def init_app(app):
    @app.post("/settings/skills/<name>/trial")
    def start_skill_trial(name):
        from .conversation_routes import submit_analysis
        prompt = request.form["prompt"].strip()
        sample = None
        if request.form.get("sample"):
            with db() as c:
                sample = c.execute("SELECT * FROM quality_sample WHERE id::text=%s AND (%s OR NOT reported)", (request.form["sample"], g.is_admin)).fetchone()
            # Questions and files that someone reported are for administrators only.
            if not sample:
                abort(404)
            prompt = sample["prompt"]
        if not prompt or len(prompt) > 8000 or "\0" in prompt or prompt.startswith("/"):
            abort(400, description=tr("Enter a request without a leading slash command."))
        with db() as c:
            skill = c.execute("SELECT * FROM personal_skill WHERE owner_id=%s AND name=%s", (g.owner, name)).fetchone()
            if not skill:
                abort(404)
            if not skill["enabled"]:
                abort(409, description=tr("Enable this skill for your account before trying it."))
            if sample:
                # The sample needs its own files, so it runs in a new workspace.
                store = {"id": quality.workspace(c, tr("Skill trial") + " · " + name)}
                quality.place_files(c, store["id"], sample["bundle"])
            else:
                store = accessible_storage(c, request.form["storage"], lock=True, analysis=True)
            if c.execute("""SELECT 1 FROM project_skill p JOIN skill_release r ON r.id=p.release_id
                    WHERE p.storage_id=%s AND p.name=%s AND p.applied AND r.state IN ('approved','closed')""", (store["id"], name)).fetchone():
                abort(409, description=tr("This workspace already uses an approved version of the skill. Choose another workspace."))
            sessions = []
            for selected, title in (([], tr("Trial without {name}")), ([name], tr("Trial with {name}"))):
                key = uuid4()
                c.execute("INSERT INTO analysis_session(id,owner_id,storage_id,title,tool_settings) VALUES (%s,%s,%s,%s,%s)",
                          (key, g.owner, store["id"], title.format(name=name)[:100], Jsonb({"model": "", "reasoning_effort": "",
                           "language": get_language(), "packages": [], "servers": [], "agents": [], "skills": selected})))
                # Review runs hold their file changes, so the second run starts from the same files.
                run_modes.select_mode(c, "review")
                submit_analysis(c, key, key, prompt)
                sessions.append(key)
            row = c.execute("""INSERT INTO skill_trial(owner_id,name,revision,prompt,without_session,with_session,expected)
                VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id""", (g.owner, name, user_skills.revision(skill), prompt, *sessions,
                sample["expected"] if sample else None)).fetchone()
        return redirect(url_for("show_skill_trial", tid=row["id"]), 303)

    @app.get("/settings/skills/trials/<uuid:tid>")
    def show_skill_trial(tid):
        with db() as c:
            trial = c.execute("SELECT * FROM skill_trial WHERE id=%s AND owner_id=%s", (tid, g.owner)).fetchone()
            if not trial:
                abort(404)
            sides = results(c, trial)
        active = any(side and side["status"] in ("queued", "running") for side in sides)
        return render_template("skill_trial.html", trial=trial, sides=sides, running=active)

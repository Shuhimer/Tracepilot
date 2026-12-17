"""Personal analysis queue across all accessible workspaces."""

from flask import g, render_template


def init_app(app, db):
    @app.get("/jobs")
    def active_jobs():
        with db() as c:
            jobs = c.execute("""
                SELECT r.id, r.session_id, r.status, r.cancel_requested, r.created_at,
                       left(r.prompt, 160) AS prompt, a.title, s.name
                FROM analysis_run r
                JOIN authorized_session a ON a.id = r.session_id
                JOIN personal_storage s ON s.id = a.storage_id
                WHERE a.owner_id = %s AND a.expires_at > now()
                  AND r.status IN ('queued', 'running') AND NOT r.access_revoked
                ORDER BY (r.status = 'running') DESC, r.created_at, r.id
            """, (g.owner,)).fetchall()
        return render_template("active_jobs.html", jobs=jobs)

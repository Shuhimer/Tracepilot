"""Personal notifications with the same live access rules for counts, reads and links."""

import os

from flask import abort, g, redirect, render_template, request, url_for

from .i18n import get_language
from .skill_library import unread_reviews


PAGE_SIZE = 40
CHANNELS = {"email": "Email", "messenger": "Company messenger"}
EVENTS = {"failed": "Scheduled run failed", "question": "Needs my answer",
          "completed": "Analysis finished after 10 minutes or more"}


def available_channels():
    configured = {name.strip() for name in os.environ.get("TRACEPILOT_NOTIFICATION_CHANNELS", "").split(",")}
    return {key: label for key, label in CHANNELS.items() if key in configured}


# A completed question stays actionable until the answer turn exists. Live
# dialogs mirror run_rpc.add_turn_state, including in-flight responses.
VISIBLE = """
    FROM run_notice n JOIN analysis_run r ON r.id=n.run_id
    JOIN authorized_session a ON a.id=r.session_id
    JOIN personal_storage s ON s.id=a.storage_id
    LEFT JOIN run_rpc_dialog d ON d.run_id=n.run_id AND d.id=n.dialog_id
    WHERE a.owner_id=%s AND a.expires_at>now() AND NOT r.access_revoked AND NOT r.inherited
      AND (
        (n.dialog_id IS NULL AND r.status IN ('failed','canceled','succeeded')
         AND (r.interaction->>'question' IS NULL OR NOT EXISTS (
             SELECT FROM analysis_run reply WHERE reply.session_id=a.id AND reply.request_key=r.id)))
        OR
        (n.dialog_id IS NOT NULL AND r.status='running' AND NOT r.cancel_requested AND d.expires_at>now()
         AND EXISTS (SELECT FROM run_rpc rpc WHERE rpc.run_id=r.id AND NOT rpc.closed)
         AND NOT EXISTS (SELECT FROM run_rpc_input i WHERE i.run_id=r.id AND i.ui_id=d.id
                         AND i.status IN ('pending','accepted')))
      )
"""


def notice_id(value):
    if not value or len(value) > 19 or not value.isascii() or not value.isdecimal() or not 0 < int(value) < 2**63:
        abort(400)
    return int(value)


def init_app(app, db):
    @app.post("/notifications/webhooks")
    def webhook_subscriptions():
        selected = set(request.form.getlist("status"))
        if selected - {"failed","succeeded","canceled"}:
            abort(400)
        with db() as c:
            if not c.execute("""SELECT 1 FROM webhook_destination
                WHERE personal AND fingerprint=%s FOR SHARE""",(request.form["target"],)).fetchone():
                abort(409)
            c.execute("DELETE FROM webhook_subscription WHERE owner_id=%s AND NOT (status=ANY(%s))",
                      (g.owner, list(selected)))
            for status in selected:
                c.execute("""INSERT INTO webhook_subscription(owner_id,status)
                    VALUES (%s,%s) ON CONFLICT DO NOTHING""",(g.owner,status))
        return redirect(url_for("notifications", webhook="1"), code=303)

    @app.post("/notifications/subscriptions")
    def save_subscriptions():
        channels = available_channels()
        if not channels:
            abort(404)
        options = {channel + ":" + event: (channel, event) for channel in channels for event in EVENTS}
        selected = set(request.form.getlist("subscription"))
        if selected - options.keys():
            abort(400)
        with db() as c:
            # Preserve pending events for unchanged subscriptions.
            for key, (channel, event) in options.items():
                if key in selected:
                    c.execute("""INSERT INTO notification_subscription(owner_id,channel,event,language)
                                 VALUES (%s,%s,%s,%s)
                                 ON CONFLICT(owner_id,channel,event) DO UPDATE SET language=excluded.language""",
                              (g.owner, channel, event, get_language()))
                else:
                    c.execute("""DELETE FROM notification_subscription
                                 WHERE owner_id=%s AND channel=%s AND event=%s""", (g.owner, channel, event))
        return redirect(url_for("notifications", saved="1"), code=303)

    @app.get("/notifications/unread")
    def notification_count():
        with db() as c:
            row = c.execute("SELECT count(*) AS unread " + VISIBLE + " AND n.read_at IS NULL",
                            (g.owner,)).fetchone()
            return {"unread": row["unread"] + len(unread_reviews(c, g.owner))}

    @app.get("/notifications")
    def notifications():
        unread = request.args.get("unread") == "1"
        newer = "after" in request.args
        older = "before" in request.args
        if newer and older:
            abort(400)
        query = """SELECT n.id,n.run_id,n.created_at,n.read_at,a.id AS session_id,s.name,
            a.title,left(r.prompt,140) AS topic,r.status,
            CASE WHEN n.dialog_id IS NOT NULL THEN coalesce(nullif(d.payload->>'title',''),'')
                 ELSE r.interaction->>'question' END AS question
        """ + VISIBLE
        params = [g.owner]
        if unread:
            query += " AND n.read_at IS NULL"
        if newer or older:
            query += " AND n.id > %s" if newer else " AND n.id < %s"
            params.append(notice_id(request.args["after" if newer else "before"]))
        query += " ORDER BY n.id ASC" if newer else " ORDER BY n.id DESC"
        with db() as c:
            webhook = c.execute("SELECT fingerprint FROM webhook_destination WHERE personal").fetchone()
            if webhook:
                webhook["statuses"] = {r["status"] for r in c.execute(
                    "SELECT status FROM webhook_subscription WHERE owner_id=%s",(g.owner,))}
            channels = available_channels()
            subscriptions = {row["channel"] + ":" + row["event"] for row in c.execute(
                "SELECT channel,event FROM notification_subscription WHERE owner_id=%s", (g.owner,)
            )} if channels else set()
            summary = c.execute("SELECT count(*) AS unread,max(n.id) AS latest " + VISIBLE +
                                " AND n.read_at IS NULL", (g.owner,)).fetchone()
            notices = c.execute(query + " LIMIT %s", [*params, PAGE_SIZE + 1]).fetchall()
            reviews = unread_reviews(c, g.owner)
        more = len(notices) > PAGE_SIZE
        notices = notices[:PAGE_SIZE]
        if newer:
            notices.reverse()
        return render_template("notifications.html", notices=notices, reviews=reviews, unread=unread, summary=summary,
                               channels=channels, webhook=webhook, events=EVENTS, subscriptions=subscriptions,
                               saved=request.args.get("saved") == "1",
                               has_newer=older or (newer and more), has_older=newer or more)

    @app.post("/notifications/read")
    def mark_notifications_read():
        # Use the rendered high-water mark so that a newer event arriving while
        # the page was open cannot be acknowledged by an old "mark all" form.
        all_items = "through" in request.form
        if all_items and "id" in request.form:
            abort(400)
        target = notice_id(request.form.get("through" if all_items else "id"))
        boundary = " AND n.id <= %s" if all_items else " AND n.id = %s"
        with db() as c:
            if all_items:
                boundary += " AND n.read_at IS NULL"
            result = c.execute("""UPDATE run_notice SET read_at=coalesce(read_at,now()) WHERE id IN
                (SELECT n.id """ + VISIBLE + boundary + ")", (g.owner, target))
            if not all_items and not result.rowcount:
                abort(404)
        return redirect(url_for("notifications", unread="1" if request.form.get("unread") == "1" else None),
                        code=303)

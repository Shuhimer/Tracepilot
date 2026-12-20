"""Cursor-paged owner and opt-in shared chat search."""

from datetime import datetime
from uuid import UUID

from flask import abort, g, request, url_for


PAGE_SIZE = 30
STATES = {"", "running", "queued", "pending", "succeeded", "failed", "canceled"}


def _boundary(value):
    try:
        stamp, sid = value.split("|")
        expires = datetime.fromisoformat(stamp)
        if expires.tzinfo is None:
            abort(400)
        return expires, UUID(sid)
    except (ValueError, OverflowError):
        abort(400)


def search(c, readable_session, readable_params):
    args = request.args
    q = args.get("q", "").strip()
    scope = args.get("scope", "mine")
    status = args.get("status", "")
    workspace = args.get("workspace", "")
    newer = "after" in args
    older = "before" in args
    if (len(q) > 200 or "\0" in q or status not in STATES or scope not in ("mine", "shared")
            or (older and newer)):
        abort(400)

    conditions = ["a.expires_at > now()"]
    params = []
    if scope == "mine":
        conditions.append("a.owner_id=%s")
        params.append(g.owner)
    else:
        # A shared result always targets the read-only view. Never widen "My chats".
        conditions.extend(["a.owner_id<>%s", readable_session])
        params.extend((g.owner, *readable_params))
    if workspace:
        try:
            workspace = str(UUID(workspace))
        except ValueError:
            abort(400)
        conditions.append("a.storage_id=%s")
        params.append(workspace)
    if newer or older:
        comparison = ">" if newer else "<"
        conditions.append(f"(a.expires_at,a.id) {comparison} (%s,%s)")
        params.extend(_boundary(args["after" if newer else "before"]))

    # Keep the normal list fast. Only search prompts for an explicit text query.
    match_join = ""
    match_fields = "NULL AS matched_id,NULL AS excerpt"
    if q:
        match_join = """LEFT JOIN LATERAL (
            SELECT r.id, substring(r.prompt FROM greatest(1, strpos(lower(r.prompt),lower(%s))-36)
                                       FOR 240) AS excerpt
            FROM analysis_run r WHERE r.session_id=a.id AND strpos(lower(r.prompt),lower(%s))>0
            ORDER BY r.created_at DESC,r.id DESC LIMIT 1
        ) hit ON true"""
        match_fields = "hit.id AS matched_id,hit.excerpt"
        params[:0] = [q, q]
        conditions.append("""(strpos(lower(a.title),lower(%s))>0 OR
                            strpos(lower(s.name),lower(%s))>0 OR hit.id IS NOT NULL)""")
        params.extend((q, q))
    if status == "pending":
        conditions.append("pending.id IS NOT NULL")
    elif status:
        conditions.append("latest.status=%s")
        params.append(status)

    direction = "ASC" if newer else "DESC"
    rows = c.execute(f"""SELECT a.id,a.owner_id,a.title AS topic,s.name,a.expires_at,
            a.expires_at<now()+interval '7 days' AS expiring,latest.status,
            pending.id AS question_id,{match_fields}
        FROM authorized_session a JOIN personal_storage s ON s.id=a.storage_id
        LEFT JOIN LATERAL (
            SELECT status FROM analysis_run WHERE session_id=a.id
            ORDER BY created_at DESC,id DESC LIMIT 1
        ) latest ON true
        LEFT JOIN LATERAL (
            SELECT r.id FROM analysis_run r WHERE r.session_id=a.id AND r.status='succeeded'
            AND r.interaction->>'question' IS NOT NULL
            AND NOT EXISTS (SELECT FROM analysis_run reply WHERE reply.session_id=a.id AND reply.request_key=r.id)
            ORDER BY r.created_at DESC,r.id DESC LIMIT 1
        ) pending ON true
        {match_join}
        WHERE {" AND ".join(conditions)}
        ORDER BY a.expires_at {direction}, a.id {direction} LIMIT %s""", [*params, PAGE_SIZE + 1]).fetchall()
    more = len(rows) > PAGE_SIZE
    rows = rows[:PAGE_SIZE]
    if newer:
        rows.reverse()

    filters = dict(q=q, scope=scope, workspace=workspace, status=status)

    def link(key, row):
        cursor = f"{row['expires_at'].isoformat()}|{row['id']}"
        return url_for("home", view="chats", **filters, **{key: cursor})

    return dict(**filters, rows=rows, filtered=bool(q or status or workspace or scope != "mine" or older or newer),
                newer=link("after", rows[0]) if rows and (older or (newer and more)) else None,
                older=link("before", rows[-1]) if rows and (newer or more) else None)

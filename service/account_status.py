"""Independent account lifecycle checks, optional for existing installations.

Directory searches are requester-scoped and are never evidence of deactivation.
Status providers must apply their own connection and request deadlines.
"""
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime
from functools import lru_cache
import logging
import os
from threading import Lock
import time

from flask import abort

from .db import db
from .site_identity import load_provider, ProviderUnavailable

_pool = ThreadPoolExecutor(max_workers=32, thread_name_prefix="account-status")
_lock = Lock()
_pending = {}
_recent = {}
ACTIVE, DISABLED, UNKNOWN = "ACTIVE", "DISABLED", "UNKNOWN"
VARIABLE = "TRACEPILOT_ACCOUNT_STATUS_PROVIDER"


def configured():
    return bool(os.getenv(VARIABLE))


@lru_cache(maxsize=1)
def provider(spec):
    return load_provider(spec, VARIABLE, ("status",))


def status(owner):
    spec = os.getenv(VARIABLE)
    if not spec:
        return UNKNOWN
    try:
        state = provider(spec).status(owner)
        if state in (ACTIVE, DISABLED, UNKNOWN):
            return state
    except Exception:
        # Provider exceptions can contain sensitive network or directory data.
        pass
    logging.warning("Account status is unavailable")
    return UNKNOWN


def statuses(owners, max_age=0, timeout=10):
    """Look up several owners at once for the controller, never while holding a lock.

    A lookup that misses the deadline counts as UNKNOWN now. Its late answer is kept for the
    next loop. Only ACTIVE answers are reused, and only for max_age seconds."""
    if not configured():
        return {owner: ACTIVE for owner in owners}
    result, waiting = {}, {}
    now = time.monotonic()
    with _lock:
        for owner in owners:
            at, state = _recent.get(owner, (0, None))
            if state == ACTIVE and now-at < max_age:
                result[owner] = state
                continue
            if owner not in _pending:
                _pending[owner] = _pool.submit(_lookup, owner)
            waiting[owner] = _pending[owner]
    wait(waiting.values(), timeout=timeout)
    for owner, future in waiting.items():
        result[owner] = future.result() if future.done() and not future.cancelled() else UNKNOWN
        if not future.done() and future.cancel():
            with _lock:
                _pending.pop(owner, None)
    return result


def _lookup(owner):
    started = time.monotonic()
    state = status(owner)
    with _lock:
        _pending.pop(owner, None)
        if len(_recent) > 10000:
            _recent.clear()
        # Count the age from the question, not from a late answer.
        _recent[owner] = (started, state)
    return state


def enforce(owner):
    if not configured():
        return
    state = status(owner)
    if state == DISABLED:
        abort(403)
    if state != ACTIVE:
        raise ProviderUnavailable


def observe(c, owner, state):
    c.execute("""INSERT INTO account_observation(owner_id,state,retry_after)
        VALUES (%s,%s,CASE WHEN %s='UNKNOWN' THEN now()+interval '1 minute' END)
        ON CONFLICT(owner_id) DO UPDATE SET state=excluded.state,
            checked_at=now(), retry_after=excluded.retry_after""", (owner,state,state))


def schedule_ready(c, row, state):
    if not configured():
        return True
    if state == DISABLED:
        c.execute("""UPDATE chat_schedule SET next_at=NULL,retry_at=NULL,alert='disabled'
                     WHERE session_id=%s""", (row["session_id"],))
        c.execute("""INSERT INTO workspace_audit(storage_id,workspace_name,actor,action,target)
            SELECT id,name,'controller','account_cleanup',%s FROM personal_storage WHERE id=%s""",
                  (row["owner_id"],row["storage_id"]))
    observe(c,row["owner_id"],state)
    return state == ACTIVE


def stop_runs(c, owner, storage=None):
    c.execute("""UPDATE analysis_run r SET access_revoked=true,
              cancel_requested=(r.status='running'),
              status=CASE WHEN r.status='queued' THEN 'canceled' ELSE r.status END,
              failure_reason='Account disabled'
              FROM analysis_session a WHERE r.session_id=a.id AND a.owner_id=%s
              AND (%s::uuid IS NULL OR a.storage_id=%s) AND r.status IN ('queued','running')""",
              (owner,storage,storage))


REUSE_SECONDS = 15


def verified_owners(limit):
    """Eligible owners before claiming, oldest request first. An outage cannot consume a slot."""
    with db() as c:
        rows = c.execute("""SELECT a.owner_id,min(r.created_at) AS first FROM analysis_run r
            JOIN authorized_session a ON a.id=r.session_id
            WHERE r.status='queued' AND NOT r.cancel_requested AND NOT r.access_revoked
                AND a.expires_at>now() AND account_status_due(a.owner_id)
                AND NOT EXISTS (SELECT FROM analysis_run busy
                                WHERE busy.status='running' AND busy.storage_id=r.storage_id)
                AND usage_block_reason(a.owner_id,r.storage_id) IS NULL
            GROUP BY a.owner_id ORDER BY first,a.owner_id LIMIT %s""", (limit,)).fetchall()
    owners = [row["owner_id"] for row in rows]
    states = statuses(owners, REUSE_SECONDS)
    with db() as c:
        for owner, state in states.items():
            observe(c,owner,state)
            if state == DISABLED:
                stop_runs(c,owner)
    return [owner for owner in owners if states[owner] == ACTIVE]


def check_running(runs):
    """Recheck on recovery too, including claims without a Kubernetes Job yet."""
    if not configured() or not runs:
        return {}
    with db() as c:
        rows=c.execute("""SELECT r.id,a.owner_id FROM analysis_run r JOIN analysis_session a ON a.id=r.session_id
            WHERE r.id=ANY(%s) AND r.status='running' AND NOT r.cancel_requested""",(list(runs),)).fetchall()
    states = statuses({row["owner_id"] for row in rows}, REUSE_SECONDS)
    return {row["id"]: states[row["owner_id"]] for row in rows}


def init_app(app):
    from .account_admin import account_lifecycle
    app.add_url_rule("/admin/accounts", view_func=account_lifecycle, methods=["GET","POST"])


def suspend(c, owner, actor):
    """Preserve all workspace data and suspend only confirmed disabled identities."""
    stopped = c.execute("""UPDATE chat_schedule SET next_at=NULL,retry_at=NULL,alert='disabled'
        WHERE owner_id=%s AND (next_at IS NOT NULL OR retry_at IS NOT NULL) RETURNING storage_id""",
        (owner,)).fetchall()
    revoked = c.execute("DELETE FROM personal_token WHERE owner_id=%s RETURNING storage_id,id",
                        (owner,)).fetchall()
    c.execute("DELETE FROM notification_subscription WHERE owner_id=%s", (owner,))
    c.execute("DELETE FROM webhook_subscription WHERE owner_id=%s", (owner,))
    stop_runs(c,owner)
    for row in revoked:
        c.execute("""INSERT INTO workspace_audit(storage_id,workspace_name,actor,action,target)
            SELECT id,name,%s,'token_revoked',%s FROM personal_storage WHERE id=%s""",
                  (actor,str(row["id"]),row["storage_id"]))
    for sid in {row["storage_id"] for row in stopped+revoked}:
        c.execute("""INSERT INTO workspace_audit(storage_id,workspace_name,actor,action,target)
            SELECT id,name,%s,'account_cleanup',%s FROM personal_storage WHERE id=%s""",
                  (actor,owner,sid))


def review_next():
    """One bounded provider lookup per controller loop outside the admission lock."""
    if not configured():
        return
    with db() as c:
        row = c.execute("""SELECT s.owner_id FROM lifecycle_subject s
            LEFT JOIN account_observation o USING(owner_id)
            WHERE o.reviewed_at IS NULL OR o.reviewed_at<now()-interval '1 hour'
            ORDER BY o.reviewed_at NULLS FIRST,s.owner_id LIMIT 1""").fetchone()
    if row:
        owner = row["owner_id"]
        state = status(owner)
        # Optional site-wide activity is informational. Missing data must never
        # be interpreted as inactivity or authorize any cleanup.
        last_seen = None
        try:
            activity = getattr(provider(os.environ[VARIABLE]), "last_active_at", None)
            if callable(activity):
                at = activity(owner)
                if isinstance(at,datetime) and at.utcoffset() is not None:
                    last_seen=at
        except Exception:
            logging.warning("Account activity is unavailable")
        with db() as c:
            observe(c,owner,state)
            c.execute("UPDATE account_observation SET reviewed_at=now(),last_active_at=%s WHERE owner_id=%s",
                      (last_seen,owner))
            if state == DISABLED:
                suspend(c, owner, "controller")

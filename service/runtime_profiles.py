"""Administrator-managed, bounded resource profiles for analysis jobs."""
import re
from uuid import UUID
from flask import abort, g, jsonify, request

FIELDS = ("id", "name", "cpu_millis", "memory_mib", "temporary_mib", "timeout_seconds", "is_default")
BOUNDS = {"cpu_millis": (100, 64000), "memory_mib": (256, 262144),
          "temporary_mib": (512, 262144), "timeout_seconds": (1, 86400)}


def validate(data):
    if not isinstance(data, dict) or set(data) - set(FIELDS) - {'workspace_ids'} or not set(FIELDS).issubset(data):
        raise ValueError("Invalid profile fields")
    if not isinstance(data['id'], str) or not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,47}', data['id']):
        raise ValueError("Invalid profile ID")
    if not isinstance(data['name'], str) or not 1 <= len(data['name'].strip()) <= 80:
        raise ValueError("Invalid name")
    if type(data['is_default']) is not bool:
        raise ValueError("Invalid default")
    for key, (lower, upper) in BOUNDS.items():
        if type(data[key]) is not int or not lower <= data[key] <= upper:
            raise ValueError("Invalid " + key)
    workspaces = data.get('workspace_ids', [])
    if not isinstance(workspaces, list) or len(workspaces) > 500:
        raise ValueError('Invalid workspaces')
    try:
        workspaces = [str(UUID(v)) for v in workspaces]
    except (ValueError, TypeError, AttributeError):
        raise ValueError('Invalid workspaces')
    if len(set(workspaces)) != len(workspaces): raise ValueError('Duplicate workspace')
    return {**data, 'name': data['name'].strip(), 'workspace_ids': workspaces, 'restricted': bool(workspaces)}


def list_profiles(c, storage_id=None, admin=False):
    rows = c.execute("""SELECT p.id,p.name,p.cpu_millis,p.memory_mib,p.temporary_mib,p.timeout_seconds,p.is_default,p.restricted,
        COALESCE((SELECT array_agg(w.storage_id::text ORDER BY w.storage_id::text) FROM runtime_profile_workspace w WHERE w.profile_id=p.id), ARRAY[]::text[]) AS workspace_ids
        FROM runtime_profile p WHERE %s OR NOT p.restricted OR EXISTS
        (SELECT 1 FROM runtime_profile_workspace w WHERE w.profile_id=p.id AND w.storage_id=%s)
        ORDER BY p.name,p.id""", (admin, storage_id)).fetchall()
    if not admin:
        for row in rows: row.pop('workspace_ids', None); row.pop('restricted', None)
    return rows


def init_app(app, db):
    @app.get('/runtime-profiles')
    def available_runtime_profiles():
        with db() as c:
            storage_id = request.args.get('storage')
            if storage_id:
                try: storage_id = str(UUID(storage_id))
                except ValueError: abort(400)
                if not c.execute("SELECT 1 FROM workspace_access WHERE storage_id=%s AND member_id=%s AND role IN ('owner','admin','editor')", (storage_id,g.owner)).fetchone(): abort(404)
            return jsonify(profiles=list_profiles(c, storage_id))

    @app.route('/admin/runtime-profiles', methods=['GET', 'POST'])
    def manage_runtime_profiles():
        if not g.is_admin: abort(403)
        with db() as c:
            if request.method == 'GET': return jsonify(profiles=list_profiles(c, admin=True))
            try:
                data = validate(request.get_json(silent=True))
            except ValueError as exc:
                return jsonify(message=str(exc)), 400
            # Serialize default changes, including concurrent creation of the first profile.
            c.execute('SELECT pg_advisory_xact_lock(%s)', (51983421,))
            if data['workspace_ids']:
                count = c.execute('SELECT count(*) AS count FROM personal_storage WHERE id=ANY(%s::uuid[])', (data['workspace_ids'],)).fetchone()['count']
                if count != len(data['workspace_ids']): return jsonify(message='Workspace unavailable'), 400
            if data['is_default']:
                c.execute('UPDATE runtime_profile SET is_default=false WHERE is_default AND id<>%s', (data['id'],))
            c.execute('''INSERT INTO runtime_profile(id,name,cpu_millis,memory_mib,temporary_mib,timeout_seconds,is_default,restricted)
                VALUES (%(id)s,%(name)s,%(cpu_millis)s,%(memory_mib)s,%(temporary_mib)s,%(timeout_seconds)s,%(is_default)s,%(restricted)s)
                ON CONFLICT(id) DO UPDATE SET name=excluded.name,cpu_millis=excluded.cpu_millis,
                memory_mib=excluded.memory_mib,temporary_mib=excluded.temporary_mib,
                timeout_seconds=excluded.timeout_seconds,is_default=excluded.is_default,restricted=excluded.restricted''', data)
            c.execute('DELETE FROM runtime_profile_workspace WHERE profile_id=%s', (data['id'],))
            for workspace_id in data['workspace_ids']:
                c.execute('INSERT INTO runtime_profile_workspace(profile_id,storage_id) VALUES (%s,%s)', (data['id'],workspace_id))
        return jsonify(profile=data)

    @app.get('/admin/runtime-profile-workspaces')
    def runtime_profile_workspaces():
        if not g.is_admin: abort(403)
        with db() as c:
            query = request.args.get('q', '').strip()[:100]
            return jsonify(workspaces=c.execute("""SELECT id::text,name,owner_id FROM personal_storage
                WHERE strpos(lower(name),lower(%s)) > 0 OR strpos(lower(owner_id),lower(%s)) > 0
                ORDER BY name,id LIMIT 50""", (query,query)).fetchall())

    @app.get('/admin/runtime-usage')
    def runtime_usage():
        if not g.is_admin: abort(403)
        with db() as c:
            # Limits are configured ceilings, not measured CPU or memory usage.
            # Inherited runs are copies and must not be counted as new executions.
            rows = c.execute("""WITH observed AS (
                SELECT r.*, COALESCE(r.runtime_profile_snapshot->>'id', '__legacy__') AS profile_id,
                    COALESCE(r.runtime_profile_snapshot->>'name', 'Default runtime') AS profile_name
                FROM analysis_run r JOIN analysis_session s ON s.id=r.session_id
                WHERE NOT r.inherited AND ((r.status='queued' AND s.expires_at>now()) OR r.status='running'
                      OR r.finished_at >= now()-interval '24 hours')
            )
            SELECT profile_id AS id, min(profile_name) AS name,
                count(*) FILTER (WHERE status='queued') AS queued,
                count(*) FILTER (WHERE status='running') AS running,
                count(*) FILTER (WHERE status='succeeded' AND finished_at >= now()-interval '24 hours') AS succeeded,
                count(*) FILTER (WHERE status='failed' AND finished_at >= now()-interval '24 hours') AS failed,
                count(*) FILTER (WHERE status='canceled' AND finished_at >= now()-interval '24 hours') AS canceled,
                count(*) FILTER (WHERE finished_at >= now()-interval '24 hours' AND started_at IS NOT NULL) AS completed_samples,
                COALESCE(sum(greatest(0,extract(epoch FROM finished_at-started_at)))
                    FILTER (WHERE finished_at >= now()-interval '24 hours' AND started_at IS NOT NULL),0)::bigint AS run_seconds,
                COALESCE(sum(COALESCE((runtime_profile_snapshot->>'cpu_millis')::integer,1000))
                    FILTER (WHERE status='running'),0)::bigint AS active_cpu_limit_millis,
                COALESCE(sum(COALESCE((runtime_profile_snapshot->>'memory_mib')::integer,1024))
                    FILTER (WHERE status='running'),0)::bigint AS active_memory_limit_mib
            FROM observed GROUP BY profile_id ORDER BY name,profile_id""").fetchall()
            state = c.execute("""SELECT status,checked_at,
                checked_at < now()-interval '90 seconds' AS stale FROM runtime_metrics_state WHERE singleton""").fetchone()
            metrics = c.execute("""SELECT COALESCE(r.runtime_profile_snapshot->>'id','__legacy__') AS id,
                    count(*) AS metrics_samples, min(m.sampled_at) AS metrics_sampled_at,
                    sum(m.cpu_millis)::double precision AS actual_cpu_millis,
                    sum(m.memory_mib)::double precision AS actual_memory_mib
                FROM runtime_metrics_sample m JOIN analysis_run r ON r.id=m.run_id
                WHERE r.status='running' AND m.sampled_at >= now()-interval '90 seconds'
                GROUP BY COALESCE(r.runtime_profile_snapshot->>'id','__legacy__')""").fetchall()
            usable = state['status'] == 'available' and not state['stale']
            by_id = {m['id']: m for m in metrics} if usable else {}
            for row in rows:
                sample = by_id.get(row['id'], {})
                row.update(metrics_samples=sample.get('metrics_samples', 0),
                    metrics_sampled_at=sample.get('metrics_sampled_at'),
                    actual_cpu_millis=sample.get('actual_cpu_millis'), actual_memory_mib=sample.get('actual_memory_mib'))
            status = 'stale' if state['status'] == 'available' and state['stale'] else state['status']
            return jsonify(period_hours=24, profiles=rows, metrics={'status':status,'checked_at':state['checked_at']})

    @app.delete('/admin/runtime-profiles/<profile_id>')
    def delete_runtime_profile(profile_id):
        if not g.is_admin: abort(403)
        with db() as c:
            c.execute('SELECT pg_advisory_xact_lock(%s)', (51983421,))
            deleted = c.execute('DELETE FROM runtime_profile WHERE id=%s RETURNING id', (profile_id,)).fetchone()
            if not deleted: abort(404)
        return '', 204

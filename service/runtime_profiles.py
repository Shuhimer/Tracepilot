"""Administrator-managed, bounded resource profiles for analysis jobs."""
import re
from uuid import UUID, uuid4
from flask import abort, g, jsonify, request
from psycopg.types.json import Jsonb

from . import runtime_registries, registry_admin
from .registry_admin import lock_profiles
from .catalog import organization_resources

FIELDS = ("id", "name", "cpu_millis", "memory_mib", "temporary_mib", "timeout_seconds", "is_default")
OPTIONAL_FIELDS = {"workspace_ids", "pip_registry", "npm_registry", "model_call_limit", "pip_policy", "npm_policy"}
CALL_LIMIT = (10, 400)
BOUNDS = {"cpu_millis": (100, 64000), "memory_mib": (256, 262144),
          "temporary_mib": (512, 262144), "timeout_seconds": (1, 86400)}


def current_bounds(c):
    return c.execute('SELECT runtime_bounds FROM system_settings WHERE singleton').fetchone()['runtime_bounds'] or BOUNDS


def validate(data, bounds):
    if not isinstance(data, dict) or set(data) - set(FIELDS) - OPTIONAL_FIELDS or not set(FIELDS).issubset(data):
        raise ValueError("Invalid profile fields")
    if not isinstance(data['id'], str) or not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,47}', data['id']):
        raise ValueError("Invalid profile ID")
    if not isinstance(data['name'], str) or not 1 <= len(data['name'].strip()) <= 80:
        raise ValueError("Invalid name")
    if type(data['is_default']) is not bool:
        raise ValueError("Invalid default")
    for key, (lower, upper) in bounds.items():
        if type(data[key]) is not int or not lower <= data[key] <= upper:
            raise ValueError("Invalid " + key)
    for field in ('pip_policy', 'npm_policy'):
        if field in data and data[field] not in ('standard', 'safe', 'blocked'):
            raise ValueError('Invalid ' + field)
    calls = data.get('model_call_limit', 40)
    if type(calls) is not int or not CALL_LIMIT[0] <= calls <= CALL_LIMIT[1]:
        raise ValueError('Invalid model_call_limit')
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
    rows = c.execute("""SELECT p.id,p.name,p.cpu_millis,p.memory_mib,p.temporary_mib,p.timeout_seconds,p.model_call_limit,p.is_default,p.restricted,p.pip_registry,p.npm_registry,
        p.pip_policy,p.npm_policy,
        COALESCE((SELECT array_agg(w.storage_id::text ORDER BY w.storage_id::text) FROM runtime_profile_workspace w WHERE w.profile_id=p.id), ARRAY[]::text[]) AS workspace_ids
        FROM runtime_profile p WHERE %s OR NOT p.restricted OR EXISTS
        (SELECT 1 FROM runtime_profile_workspace w WHERE w.profile_id=p.id AND w.storage_id=%s)
        ORDER BY p.name,p.id""", (admin, storage_id)).fetchall()
    if not admin:
        return [{key: row[key] for key in FIELDS} for row in rows]
    return rows


def init_app(app, db):
    registry_admin.init_app(app, db)

    @app.get('/runtime-profiles')
    def available_runtime_profiles():
        with db() as c:
            storage_id = request.args.get('storage')
            if storage_id:
                try: storage_id = str(UUID(storage_id))
                except ValueError: abort(400)
                if not c.execute("SELECT 1 FROM workspace_access WHERE storage_id=%s AND member_id=%s AND role IN ('owner','admin','editor')", (storage_id,g.owner)).fetchone(): abort(404)
            profiles = list_profiles(c, storage_id)
            allowed = organization_resources(c, g.owner).get("profiles")
            if allowed is not None:
                profiles = [profile for profile in profiles if profile["id"] in allowed]
            return jsonify(profiles=profiles)

    @app.put('/admin/runtime-bounds')
    def set_runtime_bounds():
        if not g.is_admin:
            abort(403)
        bounds = request.get_json(silent=True)
        if not isinstance(bounds, dict) or bounds.keys() != BOUNDS.keys():
            return jsonify(message='Specify a minimum and maximum for every resource.'), 400
        for key, (lower, upper) in BOUNDS.items():
            limits = bounds[key]
            if (not isinstance(limits, list) or len(limits) != 2
                    or any(type(value) is not int for value in limits)
                    or not lower <= limits[0] <= limits[1] <= upper):
                return jsonify(message='Invalid resource range.', field=key), 400
        with db() as c:
            lock_profiles(c)
            profiles = c.execute("""SELECT name,cpu_millis,memory_mib,temporary_mib,timeout_seconds
                                    FROM runtime_profile ORDER BY name,id""").fetchall()
            conflicts = [row['name'] for row in profiles if any(
                not low <= row[key] <= high for key, (low, high) in bounds.items())]
            if conflicts:
                return jsonify(message='Update profiles outside the proposed ranges first.',
                               conflicts=conflicts), 409
            c.execute('UPDATE system_settings SET runtime_bounds=%s WHERE singleton', (Jsonb(bounds),))
        return jsonify(bounds=bounds)

    @app.route('/admin/runtime-profiles', methods=['GET', 'POST'])
    def manage_runtime_profiles():
        if not g.is_admin:
            abort(403)
        with db() as c:
            if request.method == 'POST':
                lock_profiles(c)
            try:
                registries = registry_admin.aliases(c)
            except runtime_registries.RegistryError:
                return jsonify(message='Invalid deployment registry configuration.'), 503
            if request.method == 'GET':
                return jsonify(profiles=list_profiles(c, admin=True), bounds=current_bounds(c),
                               hard_bounds=BOUNDS, registries=registries)
            submitted = request.get_json(silent=True)
            if not isinstance(submitted, dict):
                return jsonify(message='Invalid profile fields'), 400
            creating = 'id' not in submitted
            if creating:
                submitted['id'] = str(uuid4())
            try:
                data = validate(submitted, current_bounds(c))
            except ValueError as exc:
                return jsonify(message=str(exc)), 400
            previous = {}
            if not creating:
                previous = c.execute("""SELECT pip_registry,npm_registry,pip_policy,npm_policy,restricted,model_call_limit
                                        FROM runtime_profile WHERE id=%s FOR UPDATE""",
                                     (data['id'],)).fetchone()
                if not previous:
                    return jsonify(message='Runtime profile unavailable.'), 404
            data.setdefault('model_call_limit', previous.get('model_call_limit', 40))
            for kind in ('pip', 'npm'):
                policy = kind + '_policy'
                data.setdefault(policy, previous.get(policy, 'standard'))
                field = kind + '_registry'
                alias = data.get(field, previous.get(field, ''))
                if not isinstance(alias, str) or (alias not in ('', '!disabled') and alias not in registries[kind]):
                    return jsonify(message='Registry unavailable.', field=field), 400
                data[field] = alias
            if 'workspace_ids' not in submitted and previous.get('restricted'):
                # A restricted profile may have lost its last workspace to deletion.
                data['restricted'] = True
                data['workspace_ids'] = [row['id'] for row in c.execute(
                    'SELECT storage_id::text AS id FROM runtime_profile_workspace WHERE profile_id=%s',
                    (data['id'],))]
            if data['workspace_ids']:
                spaces = c.execute('SELECT id FROM personal_storage WHERE id=ANY(%s::uuid[]) FOR KEY SHARE',
                                   (data['workspace_ids'],)).fetchall()
                if len(spaces) != len(data['workspace_ids']):
                    return jsonify(message='Workspace unavailable'), 400
            if data['is_default']:
                c.execute('UPDATE runtime_profile SET is_default=false WHERE is_default AND id<>%s', (data['id'],))
            c.execute('''INSERT INTO runtime_profile(id,name,cpu_millis,memory_mib,temporary_mib,
                    timeout_seconds,model_call_limit,is_default,restricted,pip_registry,npm_registry,pip_policy,npm_policy)
                VALUES (%(id)s,%(name)s,%(cpu_millis)s,%(memory_mib)s,%(temporary_mib)s,
                    %(timeout_seconds)s,%(model_call_limit)s,%(is_default)s,%(restricted)s,%(pip_registry)s,%(npm_registry)s,
                    %(pip_policy)s,%(npm_policy)s)
                ON CONFLICT(id) DO UPDATE SET name=excluded.name,cpu_millis=excluded.cpu_millis,
                memory_mib=excluded.memory_mib,temporary_mib=excluded.temporary_mib,
                timeout_seconds=excluded.timeout_seconds,model_call_limit=excluded.model_call_limit,is_default=excluded.is_default,
                restricted=excluded.restricted,pip_registry=excluded.pip_registry,npm_registry=excluded.npm_registry,
                pip_policy=excluded.pip_policy,npm_policy=excluded.npm_policy''', data)
            c.execute('DELETE FROM runtime_profile_workspace WHERE profile_id=%s', (data['id'],))
            for workspace_id in data['workspace_ids']:
                c.execute('INSERT INTO runtime_profile_workspace(profile_id,storage_id) VALUES (%s,%s)',
                          (data['id'], workspace_id))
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
            lock_profiles(c)
            deleted = c.execute('DELETE FROM runtime_profile WHERE id=%s RETURNING id', (profile_id,)).fetchone()
            if not deleted: abort(404)
        return '', 204

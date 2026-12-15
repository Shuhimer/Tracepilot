"""Administrator-owned, tested package registries shared across runtime profiles."""
from uuid import UUID

from flask import abort, g, jsonify, request
from psycopg.types.json import Jsonb

from . import runtime_registries


def lock_profiles(c):
    # Profile edits, alias removal and range changes share one transaction lock.
    c.execute('SELECT pg_advisory_xact_lock(%s)', (51983421,))


def aliases(c):
    choices = {kind: set(entries) for kind, entries in runtime_registries.catalog().items()}
    # If the operator later adds an existing alias, neither source may silently win.
    for row in c.execute('SELECT kind,alias FROM runtime_registry'):
        choices[row['kind']].symmetric_difference_update({row['alias']})
    return {kind: sorted(entries) for kind, entries in choices.items()}


def usage(c):
    used = {}
    for row in c.execute('SELECT name,pip_registry,npm_registry FROM runtime_profile ORDER BY name,id'):
        for kind in ('pip', 'npm'):
            alias = row[kind + '_registry']
            if alias:
                used.setdefault((kind, alias), []).append(row['name'])
    return used


def list_registries(c, managed):
    entries = {(row['kind'], row['alias']): row['content']
               for row in c.execute('SELECT kind,alias,content FROM runtime_registry')}
    deployed = {(kind, alias) for kind, names in managed.items() for alias in names}
    used = usage(c)
    rows = []
    for kind, alias in sorted(deployed | entries.keys()):
        key = (kind, alias)
        rows.append(dict(kind=kind, alias=alias, content=None if key in deployed else entries[key],
                         managed=key in deployed, conflict=key in deployed and key in entries,
                         used_by=used.get(key, [])))
    return rows


def init_app(app, db):
    @app.route('/admin/runtime-registries', methods=['GET', 'POST'])
    @app.route('/admin/runtime-registries/<kind>/<alias>', methods=['PUT', 'DELETE'])
    def manage_runtime_registries(kind=None, alias=None):
        if not g.is_admin:
            abort(403)
        try:
            managed = runtime_registries.catalog()
        except runtime_registries.RegistryError:
            return jsonify(message='Invalid deployment registry configuration.'), 503

        if request.method in ('POST', 'PUT'):
            data = request.get_json(silent=True)
            if not isinstance(data, dict) or set(data) != {'kind', 'alias', 'content', 'probe_id'}:
                return jsonify(message='Invalid registry fields.'), 400
            try:
                probe = UUID(data['probe_id'])
                candidate = runtime_registries.validate_registry(
                    {key: data[key] for key in ('kind', 'alias', 'content')})
            except (ValueError, TypeError, AttributeError):
                return jsonify(message='Invalid registry or probe ID.'), 400
            if request.method == 'PUT' and (kind, alias) != (candidate['kind'], candidate['alias']):
                return jsonify(message='Registry identity cannot change.'), 400
            kind, alias = candidate['kind'], candidate['alias']

        with db() as c:
            if request.method in ('GET', 'HEAD'):
                return jsonify(registries=list_registries(c, managed))
            lock_profiles(c)
            if alias in managed.get(kind, {}):
                return jsonify(message='Registry managed by deployment.'), 409
            exists = c.execute('SELECT 1 FROM runtime_registry WHERE kind=%s AND alias=%s',
                               (kind, alias)).fetchone()
            if request.method == 'POST' and exists:
                return jsonify(message='Registry already exists.'), 409
            if request.method != 'POST' and not exists:
                abort(404)
            used_by = usage(c).get((kind, alias), [])
            if request.method == 'DELETE':
                if used_by:
                    return jsonify(message='Registry in use.', used_by=used_by), 409
                c.execute('DELETE FROM runtime_registry WHERE kind=%s AND alias=%s', (kind, alias))
                return '', 204

            # Consume the exact tested configuration only when the write can succeed.
            proof = c.execute("""DELETE FROM connection_probe
                WHERE id=%s AND actor=%s AND scope='admin' AND kind='runtime'
                  AND status='passed' AND expires_at>clock_timestamp()
                  AND config->'registry'=%s::jsonb RETURNING id""",
                (probe, g.owner, Jsonb(candidate))).fetchone()
            if not proof:
                return jsonify(message='Run a successful test for this registry first.'), 409
            if request.method == 'POST':
                c.execute('INSERT INTO runtime_registry(kind,alias,content) VALUES (%(kind)s,%(alias)s,%(content)s)',
                          candidate)
            else:
                c.execute('UPDATE runtime_registry SET content=%(content)s WHERE kind=%(kind)s AND alias=%(alias)s',
                          candidate)
            return jsonify(registry=dict(candidate, managed=False, used_by=used_by))

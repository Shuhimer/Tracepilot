"""Verify configured package indexes inside an ordinary isolated runtime pod."""
import hmac
import json
import logging
import os
import queue
import re
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from .runtime_registries import POLICY_HEADER, supports_policy


NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
NPM_NAME = re.compile(r"(?:@[a-z0-9._-]+/)?[a-z0-9][a-z0-9._-]{0,127}\Z")


METADATA_TIMEOUTS = ('timeout', 'http408', 'http504')

# Only fixed categories may leave the sandbox. Package tools may print credentials.
INSTALL_ERRORS = {
    'tls': (b'check_hostname requires server_hostname', b'certificate verify failed', b'certificate_verify_failed', b'self_signed_cert', b'unable_to_verify', b'cert_has_expired', b'unable_to_get_issuer'),
    'dns': (b'enotfound', b'eai_again', b'name resolution', b'name or service not known', b'failed to resolve'),
    'timeout': (b'etimedout', b'timed out', b'readtimeout', b'connecttimeout', b'network timeout at:'),
    'network': (b'econnrefused', b'econnreset', b'connection refused', b'network is unreachable'),
    'access': (b'e401', b'e403', b'401 client error', b'403 client error', b'401 error', b'credentials not correct'),
    'missing': (b'e404', b'etarget', b'no matching distribution', b'no matching version'),
}


def failure_category(output):
    output = output.lower()
    return next((code for code, markers in INSTALL_ERRORS.items()
                 if any(marker in output for marker in markers)), 'failed')


def init_app(app, db):
    from flask import abort, g, jsonify, request
    from psycopg.types.json import Jsonb
    from .db import token
    from .runtime_registries import registry_maps, RegistryError, validate_registry
    @app.post('/admin/runtime/diagnostics')
    def runtime_diagnostic_start():
        if not g.is_admin:
            abort(403)
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            abort(400)
        pip_name, npm_name = data.get('pip_package', ''), data.get('npm_package', '')
        profile_id = data.get('profile_id')
        if profile_id is not None and (not isinstance(profile_id, str) or not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,47}', profile_id)):
            abort(400)
        if (not isinstance(pip_name, str) or not isinstance(npm_name, str)
                or not (pip_name or npm_name) or (pip_name and not NAME.fullmatch(pip_name))
                or (npm_name and not NPM_NAME.fullmatch(npm_name))):
            return jsonify(message='Enter a package name without a version or URL.'), 400
        config = {'pip_package': pip_name, 'npm_package': npm_name}
        if 'registry' in data:
            try:
                candidate = validate_registry(data['registry'])
            except RegistryError as error:
                return jsonify(message=str(error)), 400
            if (profile_id is not None or bool(pip_name) != (candidate['kind'] == 'pip')
                    or bool(npm_name) != (candidate['kind'] == 'npm')):
                abort(400)
            config['registry'] = candidate
        with db() as c:
            c.execute('SELECT pg_advisory_xact_lock(hashtext(%s))', (g.owner,))
            if c.execute("SELECT 1 FROM connection_probe WHERE actor=%s AND status IN ('queued','running') AND expires_at>now()", (g.owner,)).fetchone():
                return jsonify(message='A connection test is already in progress.'), 409
            profile = None
            if profile_id is not None:
                profile = c.execute("""SELECT id,name,cpu_millis,memory_mib,temporary_mib,timeout_seconds,
                    pip_policy,npm_policy,pip_registry,npm_registry,
                    runtime_registry_configs(pip_registry,npm_registry) AS configs
                    FROM runtime_profile WHERE id=%s""", (profile_id,)).fetchone()
                if not profile:
                    return jsonify(message='Runtime profile unavailable.'), 404
                if ((pip_name and profile['pip_policy'] == 'blocked') or
                        (npm_name and profile['npm_policy'] == 'blocked')):
                    return jsonify(message='Package installation blocked by profile.'), 409
                profile.update(profile.pop('configs') or {})
            config['profile'] = profile
            try:
                registry_maps(profile)
            except RegistryError:
                return jsonify(message='Runtime registry unavailable.'), 409
            row = c.execute("INSERT INTO connection_probe(actor,scope,kind,config,status) VALUES (%s,'admin','runtime',%s,'queued') RETURNING id,status", (g.owner, Jsonb(config))).fetchone()
        return jsonify(row)

    @app.get('/internal/<uuid:pid>/runtime-probe')
    def runtime_diagnostic_config(pid):
        if not hmac.compare_digest(request.headers.get('Authorization', ''), 'Bearer ' + token('probe-' + str(pid))):
            abort(403)
        with db() as c:
            row = c.execute("SELECT config FROM connection_probe WHERE id=%s AND kind='runtime' AND status='running' AND expires_at>now()", (pid,)).fetchone()
            if not row:
                abort(404)
        if not supports_policy(row['config'].get('profile'), request.headers):
            abort(409, description="Update the worker image to support package policies.")
        return jsonify(row['config'])

    @app.post('/internal/<uuid:pid>/runtime-probe')
    def runtime_diagnostic_stage(pid):
        if not hmac.compare_digest(request.headers.get('Authorization', ''), 'Bearer ' + token('probe-' + str(pid))):
            abort(403)
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            abort(400)
        if set(data) != {'stage', 'status'} or data['stage'] not in ('environment', 'registry', 'python', 'npm'):
            abort(400)
        statuses = ('running', 'passed', 'failed', *INSTALL_ERRORS)
        if data['stage'] == 'registry':
            statuses += ('http408', 'http504')
        if data['status'] not in statuses:
            abort(400)
        with db() as c:
            row = c.execute("""UPDATE connection_probe SET config = jsonb_set(config, '{stages}',
                COALESCE(config->'stages','{}'::jsonb) || %s::jsonb, true)
                WHERE id=%s AND kind='runtime' AND status='running' AND expires_at>now() RETURNING id""",
                (Jsonb({data['stage']: data['status']}), pid)).fetchone()
            if not row:
                abort(404)
        return '', 204

    @app.get('/admin/runtime/diagnostics/<uuid:pid>')
    def runtime_diagnostic_status(pid):
        if not g.is_admin:
            abort(403)
        with db() as c:
            row = c.execute("SELECT status, COALESCE(config->'stages','{}'::jsonb) AS stages FROM connection_probe WHERE id=%s AND kind='runtime' AND actor=%s AND expires_at>now()", (pid, g.owner)).fetchone()
            if not row:
                abort(404)
        return jsonify(row)


def report(stage, status):
    request = urllib.request.Request(os.environ['RUN_URL'] + '/runtime-probe',
        data=json.dumps({'stage': stage, 'status': status}).encode(),
        headers={'Authorization': 'Bearer ' + os.environ['RUN_TOKEN'], 'Content-Type': 'application/json'}, method='POST')
    try:
        with urllib.request.urlopen(request, timeout=3):
            pass
    except (OSError, ValueError):
        # Reporting never changes the actual installation result.
        pass


class RegistryCheckError(Exception):
    """Expose only a fixed failure category, never the URL or response body."""


def check_metadata(kind, package, env, timeout):
    if kind == 'pip':
        base = env['PIP_INDEX_URL']
        path = re.sub(r'[-_.]+', '-', package).lower() + '/'
        accept = 'application/vnd.pypi.simple.v1+json, text/html'
    else:
        base = env['NPM_CONFIG_REGISTRY']
        path = urllib.parse.quote(package, safe='@').replace('%2F', '%2f')
        accept = 'application/vnd.npm.install-v1+json, application/json'
    request = urllib.request.Request(base.rstrip('/') + '/' + path, headers={'Accept': accept})
    try:
        # Some mirrors reject HEAD. Open the same metadata resource as the
        # installer, without buffering its body or executing package code.
        with urllib.request.urlopen(request, timeout=timeout):
            return
    except urllib.error.HTTPError as error:
        error.close()
        category = {401:'access', 403:'access', 407:'access', 404:'missing',
                    408:'http408', 504:'http504'}.get(error.code, 'failed')
    except OSError as error:
        reason = getattr(error, 'reason', error)
        if isinstance(reason, ssl.SSLError):
            category = 'tls'
        elif isinstance(reason, socket.gaierror):
            category = 'dns'
        elif isinstance(reason, TimeoutError):
            category = 'timeout'
        else:
            category = 'network'
    raise RegistryCheckError(category)


def bounded_metadata(kind, package, env, budget):
    # A socket timeout alone cannot bound DNS lookup or a chain of redirects.
    # The one-shot worker can exit even if the resolver is still blocked.
    limit = min(5.0, budget * 0.2)
    outcome = queue.Queue(maxsize=1)

    def fetch():
        try:
            check_metadata(kind, package, env, limit)
        except Exception as error:
            outcome.put(error)
        else:
            outcome.put(None)

    threading.Thread(target=fetch, daemon=True).start()
    try:
        error = outcome.get(timeout=limit)
    except queue.Empty:
        raise RegistryCheckError('timeout') from None
    if error is not None:
        raise error


def run(config, emit=lambda _stage, _status: None, timeout=60):
    deadline = time.monotonic() + max(1, timeout - 5)
    def remaining():
        return max(0.001, deadline - time.monotonic())
    def stage(name, action):
        emit(name, 'running')
        try:
            action()
        except RegistryCheckError as error:
            emit(name, str(error))
            raise
        except subprocess.TimeoutExpired:
            emit(name, 'timeout')
            raise
        except subprocess.CalledProcessError as error:
            emit(name, getattr(error, 'category', 'failed'))
            raise
        except Exception:
            emit(name, 'failed')
            raise
        emit(name, 'passed')
    with tempfile.TemporaryDirectory() as directory:
        from .worker import agent_environment
        values = {}
        def prepare():
            candidate = config.get('registry')
            options = {'candidate':candidate} if candidate else {}
            if config.get('profile'):
                options['profile'] = config['profile']
            values['env'] = agent_environment(directory, timeout=remaining(), **options)
            values['env']['PIP_DISABLE_PIP_VERSION_CHECK'] = '1'
        stage('environment', prepare)
        candidate = config.get('registry')
        commands = []
        pip_options = ['--only-binary=:all:', '--no-input']
        npm_options = []
        if candidate:
            kind = candidate['kind']
            try:
                stage('registry', lambda: bounded_metadata(
                    kind, config[kind + '_package'], values['env'], remaining()))
            except RegistryCheckError as error:
                if str(error) not in METADATA_TIMEOUTS:
                    raise
                # A slow preflight must not prevent the package manager from
                # using its own connection settings. Installation is mandatory.
                logging.warning('%s registry metadata check: %s. Trying installation with %.1fs left.',
                                kind, error, remaining())
            if kind == 'pip':
                pip_options += ['--no-cache-dir', '--no-deps']
            else:
                npm_options = ['--prefer-online', '--cache', directory + '/fresh-cache']
        if config.get('pip_package'):
            commands.append(('python', ['python', '-m', 'pip', 'install', '--ignore-installed', '--no-compile', *pip_options, '--', config['pip_package']]))
        if config.get('npm_package'):
            commands.append(('npm', ['npm', 'install', '--ignore-scripts', '--no-audit', '--no-fund', '--no-update-notifier', *npm_options, '--prefix', directory + '/npm-project', '--', config['npm_package']]))
        if not commands:
            raise ValueError('No package specified')
        for name, command in commands:
            def install():
                with tempfile.TemporaryFile(dir=directory) as output:
                    try:
                        subprocess.run(command, env=values['env'], cwd=directory, stdin=subprocess.DEVNULL,
                                       stdout=output, stderr=subprocess.STDOUT, check=True, timeout=remaining())
                    except subprocess.CalledProcessError as error:
                        output.seek(0)
                        error.category = failure_category(output.read(65536))
                        raise
            stage(name, install)


if __name__ == '__main__':
    req = urllib.request.Request(os.environ['RUN_URL'] + '/runtime-probe', headers={'Authorization': 'Bearer ' + os.environ['RUN_TOKEN'], POLICY_HEADER: '1'})
    with urllib.request.urlopen(req, timeout=10) as response:
        run(json.load(response), emit=report, timeout=int(os.getenv('RUNTIME_PROBE_TIMEOUT', '60')))

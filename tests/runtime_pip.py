"""Verify pip and npm through a real Pi bash call with a local model and package mirror."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

from flask import Flask, Response, request
from live_rpc import auth, fixture
from registry_integration import LocalBatch, mirror
from smoke import app, controller, db, serve


POLICY_CHECKS = """set -eu
reject() {
    if "$@" >result.log 2>&1; then echo "Unexpected success $1"; exit 1; fi
    grep -i 'runtime .* policy' result.log
}
mkdir "$HOME/policy-check"
cd "$HOME/policy-check"
echo '{"name":"policy-check","version":"1.0.0","scripts":{"verify":"echo SCRIPT_OK"}}' > package.json
echo 'ignore-scripts=false' > .npmrc
test "$(npm config get ignore-scripts)" = true
npm run verify | grep SCRIPT_OK
pip --version
python3 -m pip --version
npm --version
npx --version
if test "$TRACEPILOT_PIP_POLICY" = blocked; then
    test "$PIP_NO_INDEX" = 1
    test "$(npm config get offline)" = true
    reject pip install regtest
    reject pip3 install .
    reject python -m pip -q install .
    reject npm i .
    reject npm --prefix . install regtest
    reject npm ci
    reject npm exec regtest
    reject npx regtest
    reject python "$RESTORE_HELPER" --python requirements.txt
    reject python "$RESTORE_HELPER" --npm .
    echo BLOCKED_VERIFIED
    exit 0
fi
test "$PIP_ONLY_BINARY" = :all:
test -z "${PIP_NO_BINARY:-}"
reject pip install --no-binary=:all: regtest
reject python -m pip install --only-binary=:none: regtest
echo 'raise RuntimeError("source executed")' > setup.py
echo . > requirements.txt
reject pip3 install --no-index -r requirements.txt
reject python3 -m pip install --no-index -e .
reject npm install --ignore-scripts=false regtest
reject npm --no-ignore-scripts ci
reject npx --ignore-scripts false regtest
echo SAFE_VERIFIED
"""


def model_server(policy):
    model = Flask('pip-check')
    results = []

    @model.post('/model')
    def chat():
        latest = request.json['messages'][-1]
        if latest['role'] == 'tool':
            results.append(latest['content'])
            delta, finish = {'role':'assistant', 'content':'Finished.'}, 'stop'
        else:
            # Verify pip's own effective settings, then remove redundant environment
            # overrides and require a second install from the file alone.
            command = """set -eu
test -r "$PIP_CONFIG_FILE"
test -z "${PIP_RETRIES:-}${PIP_TIMEOUT:-}${PIP_EXTRA_INDEX_URL:-}${PIP_NO_INDEX:-}"
test "$(command -v python)" = "$VIRTUAL_ENV/bin/python"
test "$(command -v pip)" = "$VIRTUAL_ENV/bin/pip"
python -m pip config list | grep -Fx "global.timeout='17'"
pip config list | grep -Fx "global.retries='0'"
pip config list | grep -Fx "global.index-url='$EXPECTED_INDEX'"
pip install --no-cache-dir --disable-pip-version-check --ignore-installed regtest
unset PIP_INDEX_URL PIP_TRUSTED_HOST
python -m pip install --no-cache-dir --disable-pip-version-check --ignore-installed regtest
python -c 'import regtest; assert regtest.value == 1'
echo PIP_FILE_VERIFIED
test -r "$NPM_CONFIG_USERCONFIG"
test "$(npm config get registry)" = "$EXPECTED_REGISTRY"
test "$(npm config get fetch-retries)" = 0
unset NPM_CONFIG_REGISTRY npm_config_registry
test "$(npm config get registry)" = "$EXPECTED_REGISTRY"
mkdir "$HOME/npm-check"
cd "$HOME/npm-check"
npm install --cache "$PWD/cache" --ignore-scripts --no-audit --no-fund regtest
node -e "if (require('./node_modules/regtest/package.json').version !== '1.0.0') process.exit(1)"
echo NPM_FILE_VERIFIED"""
            if policy != 'standard':
                command = POLICY_CHECKS + command.replace(' --ignore-scripts', '')
            call = {'index':0, 'id':'pip_check', 'type':'function',
                    'function':{'name':'bash', 'arguments':json.dumps({'command':command})}}
            delta, finish = {'role':'assistant', 'tool_calls':[call]}, 'tool_calls'

        def event(data, reason=None):
            return 'data: ' + json.dumps({'id':'fixture','model':'test-model','object':'chat.completion.chunk',
                'choices':[{'index':0,'delta':data,'finish_reason':reason}]}) + '\n\n'
        return Response(event(delta) + event({}, finish) + 'data: [DONE]\n\n', mimetype='text/event-stream')

    os.environ['MODEL_URL'] = serve(model) + '/model'
    return results


def main():
    host = serve(app)
    with tempfile.TemporaryDirectory() as tmp, mirror(Path(tmp), 'http') as (url, cert, downloads):
        root = Path(tmp)
        index = url + '/simple/'
        registry = url + '/npm/'
        npm_config = f'registry={registry}\nfetch-retries=0\n'
        config = f'[global]\nindex-url = {index}\ntrusted-host = {url.split("//")[1]}\ntimeout = 17\nretries = 0\n'
        os.environ.update(BLOB_ROOT=str(root/'blobs'), INTERNAL_URL=host, WORKER_IMAGE='local',
                          RUNTIME_CLASS='local', RUNTIME_PIP_CONFIG_MAP='default-mirror',
                          RUNTIME_NPM_CONFIG_MAP='default-npm')
        with db() as c:
            c.execute("INSERT INTO runtime_registry VALUES ('pip','local',%s)", (config,))
            c.execute("INSERT INTO runtime_registry VALUES ('npm','local',%s)", (npm_config,))
            c.execute("""INSERT INTO runtime_profile(id,name,cpu_millis,memory_mib,temporary_mib,
                timeout_seconds,is_default,pip_registry,npm_registry)
                VALUES ('test','Local',1000,1024,1024,300,true,'local','local')""")
        for mode, policy in [('admin', 'standard'), ('configmap', 'safe'), ('blocked', 'blocked')]:
            results = model_server(policy)
            with db() as c:
                c.execute("UPDATE runtime_profile SET pip_policy=%s,npm_policy=%s WHERE id='test'", (policy, policy))
            if mode == 'configmap':
                with db() as c:
                    c.execute("UPDATE runtime_profile SET pip_registry='',npm_registry='' WHERE id='test'")
            sid, rid = fixture()
            with db() as c:
                run = c.execute('SELECT id,storage_id,runtime_profile_snapshot FROM analysis_run WHERE id=%s',
                                (rid,)).fetchone()
            batch = LocalBatch(cert)
            with patch.dict(os.environ, {'S3_BUCKET':'fixture'}):
                controller.schedule(None, batch, run, profile=run['runtime_profile_snapshot'])
            container = batch.container
            env = {v['name']:v['value'] for v in container['env'] if 'value' in v}
            if policy != 'standard':
                assert env['TRACEPILOT_PIP_POLICY'] == env['TRACEPILOT_NPM_POLICY'] == policy
                env.update(PIP_NO_BINARY=':all:', PIP_ONLY_BINARY=':none:', npm_config_ignore_scripts='false',
                           NPM_CONFIG_IGNORE_SCRIPTS='false', npm_config_offline='false',
                           RESTORE_HELPER=str(Path(__file__).resolve().parents[1]/'service/restore_dependencies.py'))
            if mode == 'configmap':
                assert env['PIP_CONFIG_FILE'] == '/etc/tracepilot/pip.conf'
                assert env['NPM_CONFIG_USERCONFIG'] == '/etc/tracepilot/npmrc'
                assert env['TRACEPILOT_NPM_CONFIG_MOUNTED'] == '1'
                npmrc = root/'npmrc'
                npmrc.write_text(npm_config)
                npmrc.chmod(0o444)
                env['NPM_CONFIG_USERCONFIG'] = str(npmrc)
                mounted = root/'pip.conf'
                mounted.write_text(config)
                mounted.chmod(0o444)
                env['PIP_CONFIG_FILE'] = str(mounted)
            elif mode == 'admin':
                assert env['TRACEPILOT_PIP_CONFIG'] == config
                assert 'PIP_CONFIG_FILE' not in env
                assert env['TRACEPILOT_NPM_CONFIG'] == npm_config
                assert 'NPM_CONFIG_USERCONFIG' not in env
            workspace = root/mode
            workspace.mkdir()
            env.update(PATH=os.environ['PATH'], HOME=tmp, WORKSPACE_ROOT=str(workspace),
                       EXPECTED_INDEX=index, EXPECTED_REGISTRY=registry,
                       NPM_CONFIG_REGISTRY=url + '/fallback/upper/', npm_config_registry=url + '/fallback/lower/',
                       NPM_CONFIG_FETCH_RETRIES='1', npm_config_fetch_retries='2',
                       npm_config_userconfig=os.devnull, NO_PROXY='localhost,127.0.0.1',
                       PIP_INDEX_URL='http://127.0.0.1:1/wrong/', PIP_RETRIES='1',
                       PIP_EXTRA_INDEX_URL=url + '/fallback/', PIP_NO_INDEX='1', PIP_TIMEOUT='2')
            if policy != 'standard':
                old = app.test_client().get(f'/internal/{rid}/input', headers={'Authorization':'Bearer '+env['RUN_TOKEN']})
                assert old.status_code == 409
            downloads.clear()
            output = subprocess.check_output([sys.executable, '-m', 'service.worker'], env=env, text=True, timeout=60)
            assert f'pip · {policy.title()} / npm · {policy.title()}' in output, output
            if policy == 'blocked':
                assert len(results) == 1 and 'BLOCKED_VERIFIED' in str(results[0]), results
                assert not downloads, downloads
                print('Blocked local installs, aliases and restores', flush=True)
                continue
            if policy == 'safe':
                assert len(results) == 1 and 'SAFE_VERIFIED' in str(results[0]), results
            assert 'Index matches' in output and 'pip timeout · 17' in output
            assert 'Registry matches' in output
            assert url not in output and env['RUN_TOKEN'] not in output
            assert len(results) == 1 and 'PIP_FILE_VERIFIED' in str(results[0]), results
            assert 'NPM_FILE_VERIFIED' in str(results[0]), results
            assert downloads == {'pip', 'npm'}, downloads
            with db() as c:
                first = c.execute('SELECT kind,body FROM chat_event WHERE run_id=%s ORDER BY id LIMIT 1',
                                  (rid,)).fetchone()
            assert first['kind'] == 'environment', first['kind']
            for field in ('Index matches', 'pip timeout · 17', 'pip retries · 0', 'Runtime profile · Local',
                          'Registry matches', 'CPU 1000m', 'PIP_CONFIG_FILE', 'NO_PROXY'):
                assert field in first['body'], first['body']
            assert url not in first['body'] and env['RUN_TOKEN'] not in first['body']
            html = app.test_client().get(f'/sessions/{sid}?fragment=1', headers=auth('alice')).text
            assert 0 < html.index('class="runtime-environment"') < html.index('class="command"')
            print(mode, 'Pi verified pip.conf, npmrc, package settings and both installs', flush=True)


if __name__ == '__main__':
    main()

"""Exercise registry administration and submission snapshots in a migrated test DB."""
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from uuid import uuid4

from cancel_run import auth
from smoke import app, db, token

REGISTRIES = '/admin/runtime-registries'
PROFILES = '/admin/runtime-profiles'
DIAGNOSTICS = '/admin/runtime/diagnostics'
PIP = {'kind':'pip', 'alias':'main', 'content':'[global]\nindex-url = https://python.example.org/simple/'}
NPM = {'kind':'npm', 'alias':'main', 'content':'registry=https://npm.example.org/'}
ADMIN = auth('operator')


def test_candidate(client, candidate):
    package = {'pip_package':'pandas'} if candidate['kind'] == 'pip' else {'npm_package':'typescript'}
    response = client.post(DIAGNOSTICS, headers=ADMIN, json={**package, 'registry':candidate})
    assert response.status_code == 200, response.data
    return {**candidate, 'probe_id':response.json['id']}


def passed(client, candidate):
    payload = test_candidate(client, candidate)
    with db() as c:
        c.execute("UPDATE connection_probe SET status='passed' WHERE id=%s", (payload['probe_id'],))
    return payload


@patch.dict('os.environ', {'RUNTIME_REGISTRIES_JSON':'{"pip":{"managed":"cluster-config"}}'})
def main():
    client = app.test_client()
    user = auth('alice')
    pip_path = REGISTRIES + '/pip/main'
    npm_path = REGISTRIES + '/npm/main'
    assert client.get(REGISTRIES, headers=user).status_code == 403
    assert client.post(REGISTRIES, headers=user, json=PIP).status_code == 403
    assert client.put(pip_path, headers=user, json=PIP).status_code == 403
    assert client.delete(pip_path, headers=user).status_code == 403
    assert client.get(REGISTRIES, headers=ADMIN).json['registries'] == [
        dict(kind='pip', alias='managed', content=None, managed=True, conflict=False, used_by=[])]
    assert client.delete(REGISTRIES + '/pip/managed', headers=ADMIN).status_code == 409
    assert client.post(REGISTRIES, headers=ADMIN, json=PIP).status_code == 400
    assert client.post(REGISTRIES, headers=ADMIN, json={**PIP,'probe_id':str(uuid4())}).status_code == 409
    assert client.post(REGISTRIES, headers=ADMIN, json={
        **NPM, 'content':'//npm.example.org/:_authToken=secret', 'probe_id':str(uuid4())}).status_code == 400
    proof = test_candidate(client, PIP)
    assert client.post(REGISTRIES, headers=ADMIN, json=proof).status_code == 409
    for change in ("status='failed'", "status='passed',actor='alice'", "actor='operator',expires_at=now()"):
        with db() as c:
            c.execute("UPDATE connection_probe SET " + change + " WHERE id=%s", (proof['probe_id'],))
        assert client.post(REGISTRIES, headers=ADMIN, json=proof).status_code == 409

    proof = passed(client, PIP)
    revised = {**PIP, 'content':'[global]\nindex-url = https://new.example.org/simple/'}
    for altered in (revised, {**PIP,'alias':'other'}, NPM):
        assert client.post(REGISTRIES, headers=ADMIN, json={**proof, **altered}).status_code == 409
    assert client.post(REGISTRIES, headers=ADMIN, json=proof).status_code == 200
    assert client.put(pip_path, headers=ADMIN, json=proof).status_code == 409
    with patch.dict('os.environ', {'RUNTIME_REGISTRIES_JSON':'{"pip":{"main":"cluster-config"}}'}):
        collision = client.get(REGISTRIES, headers=ADMIN).json['registries'][0]
        assert collision['conflict'] and collision['managed'] and collision['content'] is None
        assert not client.get(PROFILES, headers=ADMIN).json['registries']['pip']
        assert client.delete(pip_path, headers=ADMIN).status_code == 409
    # A concurrent create cannot replace a newly registered value.
    second = passed(client, NPM)
    def create(_):
        with app.test_client() as other:
            return other.post(REGISTRIES, headers=ADMIN, json=second).status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(create, range(2))) == [200,409]

    assert client.get(PROFILES, headers=ADMIN).json['registries'] == {'pip':['main','managed'], 'npm':['main']}
    profile = {'name':'Analysis', 'cpu_millis':1000, 'memory_mib':1024,
               'temporary_mib':1024, 'timeout_seconds':300, 'is_default':True,
               'pip_registry':'main', 'npm_registry':'main'}
    profile['id'] = client.post(PROFILES, headers=ADMIN, json=profile).json['profile']['id']
    for path in [pip_path, npm_path]:
        blocked = client.delete(path, headers=ADMIN)
        assert blocked.status_code == 409 and blocked.json['used_by'] == ['Analysis']
    assert PIP['content'].encode() not in client.get('/runtime-profiles', headers=user).data
    assert 'content' not in client.get(PROFILES, headers=ADMIN).get_data(as_text=True)
    with db() as c:
        storage = c.execute("INSERT INTO personal_storage(owner_id,name) VALUES ('alice','Files') RETURNING id").fetchone()['id']
        session = c.execute("INSERT INTO analysis_session(owner_id,storage_id) VALUES ('alice',%s) RETURNING id", (storage,)).fetchone()['id']
        run = c.execute("""INSERT INTO analysis_run(session_id,storage_id,request_key,prompt)
                         VALUES (%s,%s,%s,'test') RETURNING id""", (session, storage, uuid4())).fetchone()['id']
    updated = passed(client, revised)
    assert client.post(REGISTRIES, headers=ADMIN, json=updated).status_code == 409
    assert client.put(npm_path, headers=ADMIN, json=updated).status_code == 400
    assert client.put(pip_path, headers=ADMIN, json=updated).status_code == 200
    with db() as c:
        snapshot = c.execute('SELECT runtime_profile_snapshot FROM analysis_run WHERE id=%s', (run,)).fetchone()['runtime_profile_snapshot']
        assert snapshot['pip_registry_content'] == PIP['content']
        assert snapshot['npm_registry_content'] == NPM['content']
    pid = client.post(DIAGNOSTICS, headers=ADMIN, json={'profile_id':profile['id'], 'pip_package':'numpy'}).json['id']
    with db() as c:
        c.execute("UPDATE connection_probe SET status='running' WHERE id=%s", (pid,))
    worker = {'Authorization':'Bearer ' + token('probe-' + pid)}
    config = client.get(f'/internal/{pid}/runtime-probe', headers=worker).json
    assert config['profile']['pip_registry_content'] == revised['content']
    assert 'content' not in client.get(DIAGNOSTICS + '/' + pid, headers=ADMIN).get_data(as_text=True)
    profile.update(pip_registry='!disabled', npm_registry='!disabled')
    assert client.post(PROFILES, headers=ADMIN, json=profile).status_code == 200
    for path in [pip_path, npm_path]:
        assert client.delete(path, headers=ADMIN).status_code == 204
    assert client.get(PROFILES, headers=ADMIN).json['registries'] == {'pip':['managed'], 'npm':[]}
    print('Registry ownership, proof binding, concurrency, profile usage and snapshots passed.')


if __name__ == '__main__':
    main()

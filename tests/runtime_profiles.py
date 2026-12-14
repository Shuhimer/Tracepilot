"""Profile authorization, validation, and immutable queued job snapshots."""
from unittest.mock import patch
from uuid import uuid4
from cancel_run import auth
from smoke import app, db, token
from service import controller


def main():
    client = app.test_client()
    admin = auth('operator')
    user = auth('alice')
    profile = {'id':'data','name':'Data','cpu_millis':2000,'memory_mib':4096,
               'temporary_mib':10240,'timeout_seconds':1800,'is_default':True}
    assert client.get('/admin/runtime-profiles', headers=user).status_code == 403
    assert client.post('/admin/runtime-profiles', json=profile, headers=user).status_code == 403
    assert client.post('/admin/runtime-profiles', json={**profile,'cpu_millis':-1}, headers=admin).status_code == 400
    assert client.post('/admin/runtime-profiles', json=profile, headers=admin).status_code == 200
    assert client.get('/runtime-profiles', headers=user).get_json()['profiles'][0]['id'] == 'data'
    diagnostics = '/admin/runtime/diagnostics'
    request = {'profile_id': 'data', 'pip_package': 'numpy'}
    assert client.post(diagnostics, json=request, headers=user).status_code == 403
    assert client.post(diagnostics, json=['invalid'], headers=admin).status_code == 400
    probe = client.post(diagnostics, json=request, headers=admin).get_json()
    pid = probe['id']
    assert probe['status'] == 'queued'
    assert client.post(diagnostics, json=request, headers=admin).status_code == 409
    internal = f'/internal/{pid}/runtime-probe'
    worker = {'Authorization': 'Bearer ' + token('probe-' + pid)}
    assert client.get(internal, headers=worker).status_code == 404
    with db() as c:
        c.execute("UPDATE connection_probe SET status='running' WHERE id=%s", (pid,))
    assert client.get(internal, headers=user).status_code == 403
    assert client.get(internal, headers=worker).json['profile']['cpu_millis'] == 2000
    assert client.post(internal, headers=worker, json=['stage', 'status']).status_code == 400
    for stage in ('environment', 'python'):
        assert client.post(internal, headers=worker, json={'stage':stage, 'status':'passed'}).status_code == 204
    assert client.get(diagnostics + '/' + pid, headers=user).status_code == 403
    assert client.get(diagnostics + '/' + pid, headers=admin).json == {
        'status':'running', 'stages':{'environment':'passed', 'python':'passed'}}
    with db() as c:
        storage = c.execute("INSERT INTO personal_storage(owner_id,name) VALUES ('alice','profile fixture') RETURNING id").fetchone()['id']
        session = c.execute("INSERT INTO analysis_session(owner_id,storage_id) VALUES ('alice',%s) RETURNING id", (storage,)).fetchone()['id']
        run = c.execute("INSERT INTO analysis_run(session_id,storage_id,request_key,prompt) VALUES (%s,%s,%s,'test') RETURNING id,runtime_profile_snapshot", (session,storage,uuid4())).fetchone()
        assert run['runtime_profile_snapshot']['cpu_millis'] == 2000
    restricted={**profile, 'id':'restricted', 'is_default':False, 'workspace_ids':[str(storage)]}
    assert client.post('/admin/runtime-profiles', json=restricted, headers=admin).status_code == 200
    assert [p['id'] for p in client.get('/runtime-profiles', headers=user).get_json()['profiles']] == ['data']
    available=client.get('/runtime-profiles?storage='+str(storage), headers=user).get_json()['profiles']
    assert {p['id'] for p in available} == {'data','restricted'}
    assert client.get('/runtime-profiles?storage='+str(storage), headers=auth('bob')).status_code == 404
    with db() as c:
        c.execute("INSERT INTO workspace_share(storage_id,member_id,role) VALUES (%s,'bob','editor')", (storage,))
    assert {p['id'] for p in client.get('/runtime-profiles?storage='+str(storage), headers=auth('bob')).get_json()['profiles']} == {'data','restricted'}
    with db() as c:
        c.execute("DELETE FROM workspace_share WHERE storage_id=%s AND member_id='bob'", (storage,))
    assert client.get('/runtime-profiles?storage='+str(storage), headers=auth('bob')).status_code == 404
    with db() as c:
        other=c.execute("INSERT INTO personal_storage(owner_id,name) VALUES ('alice','other') RETURNING id").fetchone()['id']
        denied=c.execute("INSERT INTO analysis_session(owner_id,storage_id,tool_settings) VALUES ('alice',%s,%s::jsonb) RETURNING id", (other,'{"runtime_profile":"restricted"}')).fetchone()['id']
    import psycopg
    try:
        with db() as c:
            c.execute("INSERT INTO analysis_run(session_id,storage_id,request_key,prompt) VALUES (%s,%s,%s,'test')", (denied,other,uuid4()))
        raise AssertionError('Unauthorized profile accepted')
    except psycopg.errors.RaiseException:
        pass
    assert client.delete('/admin/runtime-profiles/data', headers=admin).status_code == 204
    with db() as c:
        saved = c.execute('SELECT runtime_profile_snapshot FROM analysis_run WHERE id=%s', (run['id'],)).fetchone()['runtime_profile_snapshot']
        assert saved == run['runtime_profile_snapshot']
    created=[]
    class Batch:
        @staticmethod
        def create_namespaced_job(namespace, body, _request_timeout): created.append(body)
    env={'INTERNAL_URL':'http://web','MODEL_ID':'model','WORKER_IMAGE':'image','RUNTIME_CLASS':'','S3_BUCKET':'bucket'}
    with patch.dict('os.environ', env, clear=True), patch.object(controller,'token',return_value='test'):
        controller.schedule(None,Batch(),{'id':str(run['id'])},profile=saved)
    job=created[0]['spec']
    container=job['template']['spec']['containers'][0]
    assert job['activeDeadlineSeconds']==1800
    assert container['resources']['limits']['cpu']=='2000m'
    assert container['resources']['limits']['memory']=='4096Mi'
    assert job['template']['spec']['volumes'][1]['emptyDir']['sizeLimit']=='10240Mi'
    # Deleting the last allowed workspace must never make a profile global.
    with db() as c:
        c.execute('DELETE FROM personal_storage WHERE id=%s', (storage,))
        row=c.execute("SELECT restricted FROM runtime_profile WHERE id='restricted'").fetchone()
        assert row['restricted']
    assert not client.get('/runtime-profiles', headers=user).get_json()['profiles']
    assert not client.get('/runtime-profiles?storage='+str(other), headers=user).get_json()['profiles']
    print('Runtime profiles passed')

if __name__ == '__main__': main()

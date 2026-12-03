"""Cancellation regression; run against a dedicated, migrated test database."""
import base64
from types import SimpleNamespace as NS
from uuid import uuid4

from kubernetes.client.exceptions import ApiException
from smoke import app, controller, db, token


def auth(name):
    encoded = base64.b64encode((name + ':pw').encode()).decode()
    return {'Origin': 'https://test', 'Authorization': 'Basic ' + encoded}


def fixture(status):
    with db() as c:
        storage = c.execute("INSERT INTO personal_storage(owner_id) VALUES ('alice') RETURNING id").fetchone()['id']
        session = c.execute("INSERT INTO analysis_session(owner_id,storage_id,transcript) VALUES ('alice',%s,'original checkpoint') RETURNING id", (storage,)).fetchone()['id']
        rid = c.execute("INSERT INTO analysis_run(storage_id,session_id,request_key,prompt,status) VALUES (%s,%s,%s,'test',%s) RETURNING id", (storage,session,uuid4(),status)).fetchone()['id']
    return storage, session, rid


def row(rid):
    with db() as c:
        return c.execute('SELECT status,cancel_requested,pending_transcript FROM analysis_run WHERE id=%s', (rid,)).fetchone()


class Cluster:
    def __init__(self, rid):
        self.name = 'run-' + str(rid)
        self.job = NS(metadata=NS(uid='cancel-job',resource_version='1'),
                      status=NS(conditions=[NS(type='Complete',status='True')]))
        self.attempts = 0

    def read_namespaced_job(self, name, namespace, **kwargs):
        if name != self.name or self.job is None:
            raise ApiException(status=404)
        return self.job

    def delete_namespaced_job(self, name, namespace, *args, **kwargs):
        assert name == self.name
        options = kwargs['body']
        assert options.preconditions.uid == 'cancel-job'
        assert options.propagation_policy == 'Foreground'
        self.attempts += 1
        if self.attempts == 1:
            raise ApiException(status=503)
        self.job = None


def main():
    client = app.test_client()
    owner, other, admin = map(auth, ('alice','bob','operator'))
    storage, session, queued = fixture('queued')
    url = f'/runs/{queued}/cancel'
    assert client.post(url,headers=other).status_code == 404
    assert client.post(url,headers=admin).status_code == 404
    assert row(queued)['status'] == 'queued'
    assert client.post(url,headers=owner).status_code in (200,204,302,303)
    assert row(queued)['status'] == 'canceled'
    assert client.post(url,headers=owner).status_code in (200,204,302,303)
    assert row(queued)['status'] == 'canceled'

    storage, session, rid = fixture('running')
    original_blob, staged_blob = uuid4(), uuid4()
    with db() as c:
        c.execute('INSERT INTO workspace_file(storage_id,path,blob,size_bytes) VALUES (%s,%s,%s,1)', (storage,'file.txt',original_blob))
        c.execute('INSERT INTO workspace_change(run_id,path,blob,size_bytes) VALUES (%s,%s,%s,2)', (rid,'file.txt',staged_blob))
        c.execute("""UPDATE analysis_run SET job_uid='cancel-job',pending_transcript='new checkpoint',
            startup_reason='worker_starting' WHERE id=%s""", (rid,))
    url = f'/runs/{rid}/cancel'
    assert client.post(url,headers=other).status_code == 404
    assert client.post(url,headers=admin).status_code == 404
    assert client.post(url,headers=owner).status_code in (200,204,302,303)
    assert row(rid)['status'] == 'running' and row(rid)['cancel_requested']
    assert client.post(url,headers=owner).status_code in (200,204,302,303)
    worker = {'Authorization':'Bearer '+token(rid)}
    assert client.get(f'/internal/{rid}/input',headers=worker).status_code == 404
    assert client.put(f'/internal/{rid}/file?path=file.txt',headers=worker,data=b'bad').status_code == 404
    assert client.post(f'/internal/{rid}/event',headers=worker,json={'kind':'text','body':'bad'}).status_code == 404
    assert client.post(f'/internal/{rid}/result',headers=worker,json={'answer':'bad','transcript':'bad'}).status_code == 404
    cluster = Cluster(rid)
    for _ in range(4):
        controller.tick(None,cluster)
    assert cluster.attempts >= 2 and cluster.job is None
    assert row(rid)['status'] == 'canceled'
    with db() as c:
        assert c.execute('SELECT startup_reason FROM analysis_run WHERE id=%s',(rid,)).fetchone()['startup_reason'] is None
        assert c.execute('SELECT transcript FROM analysis_session WHERE id=%s',(session,)).fetchone()['transcript'] == 'original checkpoint'
        assert c.execute('SELECT blob FROM workspace_file WHERE storage_id=%s AND path=%s',(storage,'file.txt')).fetchone()['blob'] == original_blob
        assert not c.execute('SELECT 1 FROM workspace_change WHERE run_id=%s',(rid,)).fetchone()
    assert client.post(url,headers=owner).status_code in (200,204,302,303)
    assert row(rid)['status'] == 'canceled'

    _, _, replaced = fixture('running')
    with db() as c:
        c.execute("UPDATE analysis_run SET job_uid='original',cancel_requested=true WHERE id=%s", (replaced,))
    replacement = Cluster(replaced)
    controller.reconcile(None, replacement, replaced)
    assert replacement.attempts == 0 and row(replaced)['status'] == 'canceled'

    for status in ('succeeded','failed','canceled'):
        _, _, terminal = fixture(status)
        assert client.post(f'/runs/{terminal}/cancel',headers=owner).status_code in (200,204,302,303)
        assert row(terminal)['status'] == status

    # Revoked editor access removes permission to stop even their own chat.
    with db() as c:
        shared = c.execute("INSERT INTO personal_storage(owner_id) VALUES ('bob') RETURNING id").fetchone()['id']
        c.execute("INSERT INTO workspace_share VALUES (%s,'alice','editor')",(shared,))
        sid = c.execute("INSERT INTO analysis_session(owner_id,storage_id) VALUES ('alice',%s) RETURNING id",(shared,)).fetchone()['id']
        revoked = c.execute("INSERT INTO analysis_run(storage_id,session_id,request_key,prompt) VALUES (%s,%s,%s,'test') RETURNING id",(shared,sid,uuid4())).fetchone()['id']
        c.execute('DELETE FROM workspace_share WHERE storage_id=%s AND member_id=%s',(shared,'alice'))
    assert client.post(f'/runs/{revoked}/cancel',headers=owner).status_code == 404
    print('Cancellation authorization, idempotence, worker rejection, checkpoint safety, and deletion retry passed.')


if __name__ == '__main__':
    main()

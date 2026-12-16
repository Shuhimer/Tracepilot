"""Runtime monitoring reports persisted state and only configured resource ceilings."""
from uuid import uuid4
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch
from service import runtime_metrics
from cancel_run import auth
from smoke import app, db


def main():
    client = app.test_client()
    assert client.get('/admin/runtime-usage', headers=auth('alice')).status_code == 403
    profile={'name':'Monitoring fixture','cpu_millis':1500,'memory_mib':3072,
             'temporary_mib':2048,'timeout_seconds':900,'is_default':True}
    profile_id = client.post('/admin/runtime-profiles', json=profile, headers=auth('operator')).json['profile']['id']
    with db() as c:
        storage=c.execute("INSERT INTO personal_storage(owner_id,name) VALUES ('alice','Usage') RETURNING id").fetchone()['id']
        sid=c.execute("INSERT INTO analysis_session(owner_id,storage_id) VALUES ('alice',%s) RETURNING id", (storage,)).fetchone()['id']
        c.execute("""INSERT INTO analysis_run(session_id,storage_id,request_key,prompt,status,started_at,finished_at)
            VALUES (%s,%s,%s,'x','succeeded',now()-interval '80 seconds',now()-interval '20 seconds')""", (sid,storage,uuid4()))
        running=c.execute("""INSERT INTO analysis_run(session_id,storage_id,request_key,prompt,status,started_at,job_uid)
            VALUES (%s,%s,%s,'y','running',now(),'job-uid') RETURNING id""", (sid,storage,uuid4())).fetchone()['id']
        c.execute("""INSERT INTO analysis_run(session_id,storage_id,request_key,prompt,status)
            VALUES (%s,%s,%s,'z','queued')""", (sid,storage,uuid4()))
    result=client.get('/admin/runtime-usage',headers=auth('operator'))
    assert result.status_code==200
    usage=result.get_json()
    assert usage['period_hours']==24
    row=next(p for p in usage['profiles'] if p['id']==profile_id)
    assert (row['queued'],row['running'],row['succeeded'],row['completed_samples']) == (1,1,1,1)
    assert row['run_seconds']==60
    assert row['active_cpu_limit_millis']==1500
    assert row['active_memory_limit_mib']==3072
    assert usage['metrics']['status']=='disabled'
    assert row['actual_cpu_millis'] is None
    owner=SimpleNamespace(controller=True,kind='Job',name='run-'+str(running),uid='job-uid')
    pod=SimpleNamespace(metadata=SimpleNamespace(name='worker-pod',owner_references=[owner]))
    core=SimpleNamespace(list_namespaced_pod=lambda *a, **k: SimpleNamespace(items=[pod]))
    sample={'metadata':{'name':'worker-pod'}, 'timestamp':datetime.now(timezone.utc).isoformat(),
            'containers':[{'name':'analysis','usage':{'cpu':'250000000n','memory':'1536Mi'}}]}
    metrics=SimpleNamespace(list_namespaced_custom_object=lambda *a, **k: {'items':[sample]})
    with patch.dict('os.environ', {'RUNTIME_METRICS_ENABLED':'true'}), patch.object(runtime_metrics.client,'CustomObjectsApi',return_value=metrics):
        runtime_metrics.collect(core,'analysis-runs',force=True)
    usage=client.get('/admin/runtime-usage',headers=auth('operator')).get_json()
    row=next(p for p in usage['profiles'] if p['id']==profile_id)
    assert usage['metrics']['status']=='available'
    assert row['metrics_samples']==1 and row['actual_cpu_millis']==250 and row['actual_memory_mib']==1536
    assert row['metrics_sampled_at']
    with db() as c:
        c.execute("UPDATE runtime_metrics_sample SET sampled_at=now()-interval '91 seconds'")
    expired=client.get('/admin/runtime-usage',headers=auth('operator')).get_json()
    expired_row=next(p for p in expired['profiles'] if p['id']==profile_id)
    assert expired_row['metrics_samples']==0 and expired_row['actual_cpu_millis'] is None
    with db() as c:
        c.execute("UPDATE runtime_metrics_state SET checked_at=now()-interval '91 seconds'")
    assert client.get('/admin/runtime-usage',headers=auth('operator')).get_json()['metrics']['status']=='stale'
    owner.uid='different-job'
    with patch.dict('os.environ', {'RUNTIME_METRICS_ENABLED':'true'}), patch.object(runtime_metrics.client,'CustomObjectsApi',return_value=metrics):
        runtime_metrics.collect(core,'analysis-runs',force=True)
    mismatched=client.get('/admin/runtime-usage',headers=auth('operator')).get_json()
    mismatched_row=next(p for p in mismatched['profiles'] if p['id']==profile_id)
    assert mismatched['metrics']['status']=='available' and mismatched_row['metrics_samples']==0
    with patch.dict('os.environ', {'RUNTIME_METRICS_ENABLED':'true'}), patch.object(runtime_metrics.client,'CustomObjectsApi',side_effect=RuntimeError('missing metrics API')):
        runtime_metrics.collect(core,'analysis-runs',force=True)
    usage=client.get('/admin/runtime-usage',headers=auth('operator')).get_json()
    assert usage['metrics']['status']=='unavailable'
    row=next(p for p in usage['profiles'] if p['id']==profile_id)
    assert row['actual_cpu_millis'] is None and row['metrics_samples']==0
    with db() as c:
        c.execute("UPDATE system_settings SET metrics_enabled=false WHERE singleton")
    with patch.dict('os.environ', {'RUNTIME_METRICS_ENABLED':'true'}):
        runtime_metrics.collect(None, 'analysis-runs', force=True)
    assert client.get('/admin/runtime-usage',headers=auth('operator')).json['metrics']['status']=='disabled'
    print('Runtime monitoring passed')

if __name__ == '__main__': main()

"""Controller failure injection. Use a dedicated migrated test database."""
import os
from types import SimpleNamespace as NS
from uuid import uuid4
from kubernetes.client.exceptions import ApiException

os.environ.setdefault("USERS_JSON","{}")
os.environ.setdefault("WORKER_SECRET","test")
from service import controller
from service.app import db


def new_run(c):
    store = c.execute("INSERT INTO personal_storage(owner_id) VALUES ('recovery') RETURNING id").fetchone()["id"]
    session = c.execute("INSERT INTO analysis_session(owner_id,storage_id,tool_settings) VALUES ('recovery',%s,jsonb_build_object('language','ko')) RETURNING id",(store,)).fetchone()["id"]
    return c.execute("INSERT INTO analysis_run(storage_id,session_id,request_key,prompt,status) VALUES (%s,%s,%s,'test','running') RETURNING id",(store,session,uuid4())).fetchone()["id"]


class Cluster:
    def __init__(self):
        self.jobs = {}
        self.admission = 403
        self.patch_error = True

    def read_namespaced_job(self,name,namespace,**kwargs):
        if name not in self.jobs:
            raise ApiException(status=404)
        return self.jobs[name]

    def create_namespaced_persistent_volume_claim(self,*args,**kwargs):
        raise ApiException(status=self.admission)

    def patch_namespaced_job(self,*args,**kwargs):
        if self.patch_error:
            raise ApiException(status=503)


def main():
    cluster = Cluster()
    os.environ.setdefault("STORAGE_CLASS","test")
    with db() as c:
        denied, lost, done = [new_run(c) for _ in range(3)]
    for rid, conditions in [(lost, []), (done,[NS(type="Complete",status="True")])]:
        cluster.jobs["run-"+str(rid)] = NS(metadata=NS(uid=str(rid),resource_version="1"),status=NS(conditions=conditions))
    with db() as c:
        c.execute("UPDATE analysis_run SET pending_transcript='completed' WHERE id=%s",(done,))
    controller.tick(cluster,cluster)
    with db() as c:
        assert c.execute("SELECT 1 FROM job_cleanup WHERE run_id=%s",(done,)).fetchone()
        assert c.execute("SELECT job_uid FROM analysis_run WHERE id=%s",(lost,)).fetchone()["job_uid"] == str(lost)
    del cluster.jobs["run-"+str(lost)]
    cluster.patch_error = False
    controller.tick(cluster,cluster)
    with db() as c:
        for rid, status in [(denied,"failed"),(lost,"failed"),(done,"succeeded")]:
            assert c.execute("SELECT status FROM analysis_run WHERE id=%s",(rid,)).fetchone()["status"]==status
        assert "403" in c.execute("SELECT failure_reason FROM analysis_run WHERE id=%s",(denied,)).fetchone()["failure_reason"]
        assert "교체" in c.execute("SELECT failure_reason FROM analysis_run WHERE id=%s",(lost,)).fetchone()["failure_reason"]
        assert not c.execute("SELECT 1 FROM job_cleanup WHERE run_id=%s",(done,)).fetchone()
    print("Admission failure, lost Job and TTL retry passed.")


if __name__=="__main__": main()

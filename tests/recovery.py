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
        self.pods = []
        self.pod_reads = 0
        self.pod_read_error = None

    def read_namespaced_job(self,name,namespace,**kwargs):
        if name not in self.jobs:
            raise ApiException(status=404)
        return self.jobs[name]

    def create_namespaced_persistent_volume_claim(self,*args,**kwargs):
        raise ApiException(status=self.admission)

    def patch_namespaced_job(self,*args,**kwargs):
        if self.patch_error:
            raise ApiException(status=503)

    def list_namespaced_pod(self, namespace, *, label_selector, _request_timeout):
        assert namespace == controller.ns and label_selector == "app=analysis-run"
        self.pod_reads += 1
        if self.pod_read_error:
            raise ApiException(status=self.pod_read_error)
        return NS(items=self.pods)


def pod(rid, uid, *, scheduled="True", waiting=None):
    owner = NS(name=f"run-{rid}", uid=str(uid), kind="Job", controller=True)
    condition = NS(type="PodScheduled", status=scheduled, reason="Unschedulable", message="untrusted detail")
    container = NS(name="analysis", state=NS(waiting=NS(reason=waiting, message="untrusted image or secret")))
    return NS(metadata=NS(owner_references=[owner], deletion_timestamp=None),
              status=NS(phase="Pending", conditions=[condition], init_container_statuses=[], container_statuses=[container]))


def check_startup_diagnostics(cluster):
    with db() as c:
        image, scheduling, invalid_owner = [new_run(c) for _ in range(3)]
        for rid in (image, scheduling, invalid_owner):
            c.execute("UPDATE analysis_run SET job_uid=%s WHERE id=%s", (str(rid), rid))
            cluster.jobs[f"run-{rid}"] = NS(metadata=NS(uid=str(rid), resource_version="1"), status=NS(conditions=[]))
    cluster.pods = [
        pod(image, image, waiting="ImagePullBackOff"),
        pod(scheduling, scheduling, scheduled="False"),
        pod(invalid_owner, uuid4(), waiting="CreateContainerConfigError"),
    ]
    reads_before = cluster.pod_reads
    controller.tick(cluster, cluster)
    assert cluster.pod_reads == reads_before + 1
    with db() as c:
        for rid, expected in ((image, "image_pull_error"), (scheduling, "unschedulable"), (invalid_owner, "awaiting_pod")):
            actual = c.execute("SELECT startup_reason FROM analysis_run WHERE id=%s", (rid,)).fetchone()
            assert actual["startup_reason"] == expected
    cluster.pod_read_error = 403
    del cluster.jobs[f"run-{image}"]
    controller.tick(cluster, cluster)
    with db() as c:
        failed = c.execute("SELECT status,startup_reason FROM analysis_run WHERE id=%s", (image,)).fetchone()
        assert failed == {"status": "failed", "startup_reason": "image_pull_error"}
        assert c.execute("SELECT status FROM analysis_run WHERE id=%s", (scheduling,)).fetchone()["status"] == "running"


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
    check_startup_diagnostics(cluster)
    print("Admission failure, lost Job, TTL retry and startup diagnostics passed.")


if __name__=="__main__": main()

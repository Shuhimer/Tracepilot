"""Shared runtime admission and Job deadlines. Use a dedicated migrated database."""
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace as NS
from uuid import uuid4

from kubernetes.client.exceptions import ApiException

os.environ.setdefault("USERS_JSON", "{}")
os.environ.update(INTERNAL_URL="http://test", WORKER_IMAGE="worker", MODEL_ID="model",
                  RUNTIME_CLASS="sandbox", S3_BUCKET="test", WORKER_SECRET="test")
from service import controller
from service.app import db


class Cluster:
    def __init__(self):
        self.jobs = {}
        self.unreadable = set()
        self.submitting = Event()
        self.allow_submit = Event()

    def read_namespaced_job(self, name, namespace, **kwargs):
        if name in self.unreadable:
            raise ApiException(status=403)
        if name not in self.jobs:
            raise ApiException(status=404)
        return self.jobs[name]

    def create_namespaced_job(self, namespace, body, **kwargs):
        name = body["metadata"]["name"]
        if name in self.jobs:
            raise ApiException(status=409)
        if name.startswith("probe-"):
            self.submitting.set()
            assert self.allow_submit.wait(10)
        job = NS(metadata=NS(uid=str(uuid4()), resource_version="1"), status=NS(conditions=[]),
                 spec=body["spec"])
        self.jobs[name] = job
        return job

    def patch_namespaced_job(self, *args, **kwargs):
        pass


def set_limits(c, capacity, analysis_timeout, probe_timeout):
    c.execute("""UPDATE system_settings SET max_runtimes=%s, analysis_timeout_seconds=%s,
        probe_timeout_seconds=%s WHERE singleton""", (capacity, analysis_timeout, probe_timeout))


def new_analysis(c):
    store = c.execute("INSERT INTO personal_storage(owner_id) VALUES ('capacity') RETURNING id").fetchone()["id"]
    session = c.execute("""INSERT INTO analysis_session(owner_id,storage_id)
        VALUES ('capacity',%s) RETURNING id""", (store,)).fetchone()["id"]
    return c.execute("""SELECT submit_analysis('capacity',%s,%s,'test') AS id""",
                     (session, uuid4())).fetchone()["id"]


def new_probe(c):
    return c.execute("""INSERT INTO connection_probe(actor,scope,kind,config,status)
        VALUES ('capacity','personal','servers','{}','queued') RETURNING id""").fetchone()["id"]


def status(table, key):
    with db() as c:
        return c.execute(f"SELECT status FROM {table} WHERE id=%s", (key,)).fetchone()


def main():
    cluster = Cluster()
    with db() as c:
        set_limits(c, 1, 123, 37)
        first_probe = new_probe(c)
        first_run = new_analysis(c)

    # The competing tick must see the probe reservation while its create call is pending.
    with ThreadPoolExecutor(max_workers=2) as executor:
        probe_admission = executor.submit(controller.check_probes, None, cluster)
        try:
            assert cluster.submitting.wait(10)
            assert status("connection_probe", first_probe) == {"status": "running"}
            executor.submit(controller.tick, None, cluster).result(timeout=5)
            assert status("analysis_run", first_run) == {"status": "queued"}
        finally:
            cluster.allow_submit.set()
        probe_admission.result(timeout=5)
    first_probe_name = "probe-" + str(first_probe)
    first_probe_job = cluster.jobs[first_probe_name]
    assert first_probe_job.spec["activeDeadlineSeconds"] == 37

    # An unreadable Job still reserves capacity.
    cluster.unreadable.add(first_probe_name)
    controller.tick(None, cluster)
    assert status("connection_probe", first_probe) == {"status": "running"}
    cluster.unreadable.clear()

    # An expired proof does not free capacity until its Job stops running.
    with db() as c:
        c.execute("UPDATE connection_probe SET expires_at=now() WHERE id=%s", (first_probe,))
    controller.tick(None, cluster)
    assert status("analysis_run", first_run) == {"status": "queued"}
    first_probe_job.status.conditions = [NS(type="Failed", status="True", reason="DeadlineExceeded")]
    controller.tick(None, cluster)
    assert status("connection_probe", first_probe) is None
    controller.tick(None, cluster)
    first_run_job = cluster.jobs["run-" + str(first_run)]
    assert first_run_job.spec["activeDeadlineSeconds"] == 123

    with db() as c:
        set_limits(c, 2, 190, 51)
        second_probe = new_probe(c)
    controller.check_probes(None, cluster)
    second_probe_job = cluster.jobs["probe-" + str(second_probe)]
    assert second_probe_job.spec["activeDeadlineSeconds"] == 51

    # Lowering the cap lets existing Jobs finish and blocks new reservations.
    with db() as c:
        set_limits(c, 1, 190, 51)
        second_run = new_analysis(c)
        third_probe = new_probe(c)
    controller.tick(None, cluster)
    assert first_run_job.spec["activeDeadlineSeconds"] == 123
    assert status("analysis_run", second_run) == {"status": "queued"}
    assert status("connection_probe", third_probe) == {"status": "queued"}

    # A zero limit keeps reconciliation active while holding both queues.
    with db() as c:
        set_limits(c, 0, 190, 51)
    first_run_job.status.conditions = [NS(type="Failed", status="True", reason="DeadlineExceeded")]
    second_probe_job.status.conditions = [NS(type="Complete", status="True")]
    controller.tick(None, cluster)
    with db() as c:
        row = c.execute("SELECT status,failure_reason FROM analysis_run WHERE id=%s", (first_run,)).fetchone()
    assert row == {"status": "failed", "failure_reason": "The analysis Job timed out."}
    assert status("connection_probe", second_probe) == {"status": "passed"}
    assert status("analysis_run", second_run) == {"status": "queued"}
    assert status("connection_probe", third_probe) == {"status": "queued"}

    with db() as c:
        set_limits(c, 1, 190, 51)
    controller.tick(None, cluster)
    second_run_job = cluster.jobs["run-" + str(second_run)]
    assert second_run_job.spec["activeDeadlineSeconds"] == 190
    assert status("connection_probe", third_probe) == {"status": "queued"}
    second_run_job.status.conditions = [NS(type="Failed", status="True", reason="DeadlineExceeded")]
    controller.tick(None, cluster)
    assert status("connection_probe", third_probe) == {"status": "running"}
    with db() as c:
        c.execute("""UPDATE connection_probe SET kind='runtime', scope='admin',
            config='{"stages":{"environment":"passed","python":"running"}}' WHERE id=%s""", (third_probe,))
    job = cluster.jobs["probe-" + str(third_probe)]
    job.status.conditions = [NS(type="Failed", status="True", reason="DeadlineExceeded")]
    controller.reconcile_probe(None, cluster, third_probe)
    with db() as c:
        row = c.execute("SELECT status,config->'stages' AS stages FROM connection_probe WHERE id=%s",
                        (third_probe,)).fetchone()
    assert row == {"status":"failed", "stages":{"environment":"passed","python":"deadline","job":"deadline"}}
    print("Concurrent admission, runtime pause and resume, Job deadlines and probe expiry passed.")


if __name__ == "__main__":
    main()

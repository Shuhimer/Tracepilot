import logging
import os
import time
from kubernetes import client, config
from kubernetes.client.exceptions import ApiException
from .app import db, token

ns = os.environ.get("RUN_NAMESPACE","analysis-runs")


def ensure(create, body):
    try:
        create(ns,body)
    except ApiException as error:
        if error.status != 409:
            raise


def schedule(core,batch,run):
    rid = str(run["id"])
    name = "run-"+rid
    pvc = "data-"+str(run["storage_id"])
    ensure(core.create_namespaced_persistent_volume_claim,{
        "metadata":{"name":pvc},"spec":{"accessModes":["ReadWriteOncePod"],
        "storageClassName":os.environ["STORAGE_CLASS"],"resources":{"requests":{"storage":"2Gi"}}}})
    env = {"RUN_URL":os.environ["INTERNAL_URL"]+"/internal/"+rid,"RUN_TOKEN":token(rid),"MODEL_ID":os.environ["MODEL_ID"]}
    container = {"name":"analysis","image":os.environ["WORKER_IMAGE"],"command":["python","-m","service.worker"],
        "env":[{"name":k,"value":v} for k,v in env.items()],
        "securityContext":{"allowPrivilegeEscalation":False,"readOnlyRootFilesystem":True,"capabilities":{"drop":["ALL"]}},
        "resources":{"limits":{"cpu":"1","memory":"1Gi","ephemeral-storage":"1Gi"},"requests":{"cpu":"100m","memory":"256Mi"}},
        "volumeMounts":[{"name":"workspace","mountPath":"/workspace"},{"name":"tmp","mountPath":"/tmp"}]}
    pod = {"restartPolicy":"Never","automountServiceAccountToken":False,"runtimeClassName":os.environ["RUNTIME_CLASS"],
        "securityContext":{"runAsNonRoot":True,"runAsUser":10001,"fsGroup":10001,"seccompProfile":{"type":"RuntimeDefault"}},
        "containers":[container],"volumes":[{"name":"workspace","persistentVolumeClaim":{"claimName":pvc}},
                                           {"name":"tmp","emptyDir":{"sizeLimit":"512Mi"}}]}
    ensure(batch.create_namespaced_job,{"metadata":{"name":name},"spec":{"backoffLimit":0,"activeDeadlineSeconds":900,
        "template":{"metadata":{"labels":{"app":"analysis-run"}},"spec":pod}}})


def tick(core,batch):
    with db() as c:
        # Serializes capacity checks across controller replicas.
        c.execute("SELECT pg_advisory_xact_lock(51983417)")
        running = c.execute("SELECT * FROM analysis_run WHERE status='running'").fetchall()
        if len(running)<int(os.environ.get("MAX_JOBS","8")):
            running += c.execute("SELECT * FROM claim_analysis()").fetchall()
    for run in running:
        name = "run-"+str(run["id"])
        try:
            job = batch.read_namespaced_job(name,ns)
        except ApiException as e:
            if e.status != 404: raise
            schedule(core,batch,run)
            continue
        terminal = {x.type for x in job.status.conditions or [] if x.status=="True"}
        if not terminal.intersection({"Complete","Failed"}): continue
        with db() as c:
            row = c.execute("SELECT pending_transcript FROM analysis_run WHERE id=%s AND status='running' FOR UPDATE",(run["id"],)).fetchone()
            if not row: continue
            success = "Complete" in terminal and bool(row["pending_transcript"])
            if success:
                c.execute("UPDATE analysis_session SET transcript=%s WHERE id=%s",(row["pending_transcript"],run["session_id"]))
            c.execute("UPDATE analysis_run SET status=%s,pending_transcript=NULL WHERE id=%s",("succeeded" if success else "failed",run["id"]))
        batch.patch_namespaced_job(name,ns,{"spec":{"ttlSecondsAfterFinished":120}})
    with db() as c:
        c.execute("DELETE FROM analysis_session a WHERE expires_at<=now() AND NOT EXISTS(SELECT FROM analysis_run r WHERE r.session_id=a.id AND status='running')")


if __name__=="__main__":
    config.load_incluster_config()
    core,batch=client.CoreV1Api(),client.BatchV1Api()
    while True:
        try: tick(core,batch)
        except Exception: logging.exception("controller reconciliation failed")
        time.sleep(3)

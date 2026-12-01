import logging
import os
import time
from kubernetes import client, config
from kubernetes.client.exceptions import ApiException
from .app import db, token
from .branches import checkpoint_id
from .i18n import tr, set_language

ns = os.environ.get("RUN_NAMESPACE","analysis-runs")


def ensure(create, body):
    try:
        return create(ns,body,_request_timeout=10)
    except ApiException as error:
        if error.status != 409:
            raise


def schedule(core,batch,run,probe=False):
    rid = str(run["id"])
    name = ("probe-" if probe else "run-")+rid
    if probe or os.getenv("S3_BUCKET"):
        volume={"emptyDir":{"sizeLimit":"2Gi" if probe else "4Gi"}}
    else:
        pvc = "data-"+str(run["storage_id"])
        volume={"persistentVolumeClaim":{"claimName":pvc}}
        ensure(core.create_namespaced_persistent_volume_claim,{
            "metadata":{"name":pvc},"spec":{"accessModes":["ReadWriteOncePod"],
            "storageClassName":os.environ["STORAGE_CLASS"],"resources":{"requests":{"storage":"4Gi"}}}})
    env = {"RUN_URL":os.environ["INTERNAL_URL"]+"/internal/"+rid,"RUN_TOKEN":token(rid),"MODEL_ID":os.environ["MODEL_ID"]}
    container = {"name":"analysis","image":os.environ["WORKER_IMAGE"],"command":["python","-m","service.worker"],
        "env":[{"name":k,"value":v} for k,v in env.items()],
        "securityContext":{"allowPrivilegeEscalation":False,"readOnlyRootFilesystem":True,"capabilities":{"drop":["ALL"]}},
        "resources":{"limits":{"cpu":"1","memory":"1Gi","ephemeral-storage":"1Gi" if probe else "5Gi"},"requests":{"cpu":"100m","memory":"256Mi"}},
        "volumeMounts":[{"name":"workspace","mountPath":"/workspace"},{"name":"tmp","mountPath":"/tmp"}]}
    if not probe:
        # Kubernetes creates a fresh subdirectory in either volume for each pod.
        container["env"].extend([
            {"name":"POD_UID","valueFrom":{"fieldRef":{"fieldPath":"metadata.uid"}}},
            {"name":"PRIVATE_WORKSPACE_MOUNT","value":"1"},
        ])
        container["volumeMounts"][0]["subPathExpr"]="tracepilot-runs/$(POD_UID)"
    if probe:
        container["command"]=["python","-m","service.mcp_probe"]
        env["RUN_TOKEN"]=token("probe-"+rid)
        container["env"]=[{"name":k,"value":v} for k,v in env.items() if k!="MODEL_ID"]
    pod = {"restartPolicy":"Never","automountServiceAccountToken":False,"runtimeClassName":os.environ["RUNTIME_CLASS"],
        "securityContext":{"runAsNonRoot":True,"runAsUser":10001,"fsGroup":10001,"seccompProfile":{"type":"RuntimeDefault"}},
        "containers":[container],"volumes":[{"name":"workspace",**volume},
                                           {"name":"tmp","emptyDir":{"sizeLimit":"512Mi"}}]}
    return ensure(batch.create_namespaced_job,{"metadata":{"name":name},"spec":{"backoffLimit":0,"activeDeadlineSeconds":60 if probe else 900,
        **({"ttlSecondsAfterFinished":180} if probe else {}),
        "template":{"metadata":{"labels":{"app":"analysis-run"}},"spec":pod}}})


def reconcile_cancellation(c, batch, rid, name, job):
    if job is not None:
        if not getattr(job.metadata, "deletion_timestamp", None):
            try:
                batch.delete_namespaced_job(name, ns, body=client.V1DeleteOptions(
                    propagation_policy="Foreground",
                    preconditions=client.V1Preconditions(uid=str(job.metadata.uid)),
                ), _request_timeout=10)
            except ApiException as exc:
                if exc.status not in (404, 409):
                    raise
        # Keep the workspace reserved until a subsequent read sees the Job gone.
        return

    c.execute("DELETE FROM workspace_change WHERE run_id=%s", (rid,))
    c.execute("DELETE FROM run_preview WHERE run_id=%s", (rid,))
    c.execute("""UPDATE analysis_run SET status='canceled',answer=NULL,report=NULL,interaction=NULL,
        pending_transcript=NULL,pending_folders=NULL,failure_reason=NULL WHERE id=%s""", (rid,))


def reconcile(core, batch, rid):
    name = "run-" + str(rid)
    with db() as c:
        run = c.execute("""SELECT id, storage_id, session_id, job_uid, access_revoked, cancel_requested,
            pending_transcript, pending_folders, tool_settings
            FROM analysis_run WHERE id=%s AND status='running' FOR UPDATE SKIP LOCKED""", (rid,)).fetchone()
        if not run:
            return
        set_language((run["tool_settings"] or {}).get("language", "en"))
        reason=tr("The running Kubernetes Job disappeared or was replaced.")
        job = None
        try:
            job = batch.read_namespaced_job(name, ns, _request_timeout=10)
        except ApiException as exc:
            if exc.status != 404:
                raise
            if not run["cancel_requested"] and not run["job_uid"] and not run["access_revoked"]:
                try:
                    job = schedule(core, batch, run)
                except ApiException as create_error:
                    if create_error.status not in (400, 403, 422):
                        raise
                    reason=tr("Kubernetes rejected creation of the analysis Job (HTTP {status}).").format(status=create_error.status)
                    logging.warning("Job admission refused for run %s (HTTP %s)", rid, create_error.status)
                else:
                    if job is None:
                        # A concurrent request already created this Job.
                        return

        uid = str(job.metadata.uid) if job else None
        if run["cancel_requested"]:
            if job and run["job_uid"] not in (None, uid):
                # The original Job is gone. Its replacement is a different object.
                job = None
            reconcile_cancellation(c, batch, rid, name, job)
            return

        if job and run["job_uid"] in (None, uid):
            terminal = {x.type for x in (job.status.conditions if job.status else []) or [] if x.status == "True"}
            if not terminal.intersection({"Complete", "Failed"}):
                if not run["job_uid"]:
                    c.execute("UPDATE analysis_run SET job_uid=%s WHERE id=%s", (uid, rid))
                return
            deadline=any(getattr(x,"reason",None)=="DeadlineExceeded" and x.status=="True" for x in job.status.conditions or [])
            reason=(tr("The analysis Job timed out.") if deadline else
                    tr("The worker exited before saving the analysis results. An administrator should check the Job status."))
            success = "Complete" in terminal and bool(run["pending_transcript"]) and not run["access_revoked"]
            c.execute("INSERT INTO job_cleanup VALUES (%s,%s) ON CONFLICT DO NOTHING", (rid, uid))
        else:
            # An observed Job disappeared or was replaced. Replaying could
            # repeat file changes; keep the previous conversation checkpoint.
            success = False
        if not success:
            c.execute("UPDATE analysis_run SET failure_reason=COALESCE(failure_reason,%s) WHERE id=%s",(reason,rid))
        if success:
            c.execute("""DELETE FROM workspace_file f USING workspace_change d
                WHERE d.run_id=%s AND d.blob IS NULL AND f.storage_id=%s AND f.path=d.path""",(rid,run["storage_id"]))
            c.execute("""INSERT INTO workspace_file(storage_id,path,blob,size_bytes)
                SELECT %s,path,blob,size_bytes FROM workspace_change WHERE run_id=%s AND blob IS NOT NULL
                ON CONFLICT(storage_id,path) DO UPDATE SET blob=excluded.blob,legacy_id=NULL,size_bytes=excluded.size_bytes""",(run["storage_id"],rid))
            if run["pending_folders"] is not None:
                c.execute("DELETE FROM workspace_folder WHERE storage_id=%s",(run["storage_id"],))
                c.execute("INSERT INTO workspace_folder SELECT %s,unnest(%s::text[])",(run["storage_id"],run["pending_folders"]))
            c.execute("UPDATE analysis_session SET transcript=%s WHERE id=%s",
                      (run["pending_transcript"], run["session_id"]))
        c.execute("DELETE FROM run_preview WHERE run_id=%s AND (kind NOT IN ('markdown','html') OR NOT %s)",(rid,success))
        c.execute("UPDATE analysis_run SET status=%s,pending_transcript=NULL,pending_folders=NULL,transcript_checkpoint=%s WHERE id=%s",
                  ("succeeded" if success else "failed", checkpoint_id(run["pending_transcript"]) if success else None, rid))


def cleanup_jobs(batch):
    with db() as c:
        rows = c.execute("SELECT * FROM job_cleanup").fetchall()
    for row in rows:
        try:
            name = "run-" + str(row["run_id"])
            job = batch.read_namespaced_job(name, ns, _request_timeout=10)
            if str(job.metadata.uid) == row["job_uid"]:
                batch.patch_namespaced_job(name, ns, {
                    "metadata": {"resourceVersion": job.metadata.resource_version},
                    "spec": {"ttlSecondsAfterFinished": 120}
                }, _request_timeout=10)
        except ApiException as exc:
            if exc.status != 404:
                logging.warning("Job cleanup pending for %s (HTTP %s)", name, exc.status)
                continue
        with db() as c:
            c.execute("DELETE FROM job_cleanup WHERE run_id=%s", (row["run_id"],))


def check_probes(core,batch,capacity):
    with db() as c:
        c.execute("DELETE FROM connection_probe WHERE expires_at<=now()")
        pending=c.execute("""SELECT id,status FROM connection_probe WHERE kind='servers' AND status IN ('queued','running')
            ORDER BY status DESC,expires_at FOR UPDATE SKIP LOCKED""").fetchall()
        occupied=sum(row["status"]=="running" for row in pending)
        for row in pending:
            if row["status"]=="queued" and occupied>=capacity: continue
            try:
                if row["status"]=="queued":
                    schedule(core,batch,row,probe=True)
                    status="running"
                    occupied+=1
                else:
                    job=batch.read_namespaced_job("probe-"+str(row["id"]),ns,_request_timeout=5)
                    conditions={v.type for v in (job.status.conditions or []) if v.status=="True"}
                    if not conditions.intersection({"Failed","Complete"}): continue
                    status="passed" if "Complete" in conditions else "failed"
            except ApiException as error:
                if error.status not in (400,403,404,422): raise
                status="failed"
            c.execute("UPDATE connection_probe SET status=%s WHERE id=%s",(status,row["id"]))


def tick(core,batch):
    with db() as c:
        c.execute("SELECT pg_advisory_xact_lock(51983417)")
        running = c.execute("SELECT id FROM analysis_run WHERE status='running'").fetchall()
        probing=c.execute("SELECT count(*) AS n FROM connection_probe WHERE status='running' AND expires_at>now()").fetchone()["n"]
        if len(running)+probing<int(os.environ.get("MAX_JOBS","8")):
            running += c.execute("SELECT id FROM claim_analysis()").fetchall()
    for run in running:
        try:
            reconcile(core, batch, run["id"])
        except Exception:
            logging.exception("Could not reconcile run %s", run["id"])
    cleanup_jobs(batch)
    check_probes(core,batch,max(0,int(os.environ.get("MAX_JOBS","8"))-len(running)))
    with db() as c:
        c.execute("DELETE FROM analysis_session a WHERE expires_at<=now() AND NOT EXISTS(SELECT FROM analysis_run r WHERE r.session_id=a.id AND status='running')")


if __name__=="__main__":
    config.load_incluster_config()
    core,batch=client.CoreV1Api(),client.BatchV1Api()
    while True:
        try: tick(core,batch)
        except Exception: logging.exception("controller reconciliation failed")
        time.sleep(3)

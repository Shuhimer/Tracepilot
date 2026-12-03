import logging
import os
import time
from kubernetes import client, config
from kubernetes.client.exceptions import ApiException
from urllib3.exceptions import HTTPError
from .app import db, token
from .branches import checkpoint_id
from .run_files import capture_outputs
from .i18n import tr, set_language
from .system_settings import RUNTIME_ADMISSION_LOCK, current_settings

ns = os.environ.get("RUN_NAMESPACE","analysis-runs")

STARTUP_WAIT_REASONS = {
    "ErrImagePull": "image_pull_error",
    "ImagePullBackOff": "image_pull_error",
    "ErrImageNeverPull": "image_pull_error",
    "InvalidImageName": "image_pull_error",
    "CreateContainerConfigError": "container_error",
    "CreateContainerError": "container_error",
    "RunContainerError": "container_error",
    "CrashLoopBackOff": "container_error",
}


def pod_startup_reason(status):
    if not status:
        return "scheduling"
    scheduled = next((condition for condition in status.conditions or [] if condition.type == "PodScheduled"), None)
    if scheduled and scheduled.status == "False":
        return "unschedulable" if scheduled.reason == "Unschedulable" else "scheduling"
    containers = list(status.init_container_statuses or [])
    containers.extend(container for container in status.container_statuses or [] if container.name == "analysis")
    for container in containers:
        waiting = container.state.waiting if container.state else None
        if waiting and waiting.reason in STARTUP_WAIT_REASONS:
            return STARTUP_WAIT_REASONS[waiting.reason]
    if status.phase == "Running":
        return "worker_starting"
    return "container_setup" if scheduled and scheduled.status == "True" else "scheduling"


def observe_startup_pods(core):
    list_pods = getattr(core, "list_namespaced_pod", None)
    if not list_pods:
        return None
    try:
        pods = list_pods(ns, label_selector="app=analysis-run", _request_timeout=2).items
    except (ApiException, HTTPError):
        # Reconciliation still works when Pod reads are unavailable or forbidden.
        return None
    observed = {}
    for pod in pods:
        if pod.metadata.deletion_timestamp or (pod.status and pod.status.phase in ("Succeeded", "Failed")):
            continue
        owner = next((ref for ref in pod.metadata.owner_references or [] if ref.controller and ref.kind == "Job"), None)
        if owner and owner.name.startswith("run-"):
            observed[(owner.name, owner.uid)] = pod_startup_reason(pod.status)
    return observed


def ensure(create, body):
    try:
        return create(ns,body,_request_timeout=10)
    except ApiException as error:
        if error.status != 409:
            raise


def schedule(core,batch,run,probe=False,*,timeout_seconds=None):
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
    if timeout_seconds is None:
        timeout_seconds = 60 if probe else 900
    return ensure(batch.create_namespaced_job,{"metadata":{"name":name},"spec":{"backoffLimit":0,"activeDeadlineSeconds":timeout_seconds,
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


def reconcile(core, batch, rid, startup_pods=None):
    name = "run-" + str(rid)
    with db() as c:
        run = c.execute("""SELECT id, storage_id, session_id, job_uid, access_revoked, cancel_requested,
            pending_transcript, pending_folders, tool_settings, worker_started_at, startup_reason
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
                    job = schedule(core, batch, run, timeout_seconds=current_settings(c)["analysis_timeout_seconds"])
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
                startup_reason = run["startup_reason"]
                if startup_pods is not None and run["worker_started_at"] is None and not run["access_revoked"]:
                    startup_reason = startup_pods.get((name, uid), "awaiting_pod")
                if not run["job_uid"] or startup_reason != run["startup_reason"]:
                    c.execute("UPDATE analysis_run SET job_uid=%s,startup_reason=%s WHERE id=%s", (uid,startup_reason,rid))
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
            capture_outputs(c, rid, run["storage_id"])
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


def cleanup_workspace_pvcs(core):
    with db() as c:
        pending = c.execute("SELECT storage_id FROM workspace_pvc_cleanup").fetchall()
    for row in pending:
        storage = row["storage_id"]
        name = "data-" + str(storage)
        try:
            core.delete_namespaced_persistent_volume_claim(name, ns, _request_timeout=10)
        except ApiException as exc:
            if exc.status != 404:
                logging.warning("Workspace PVC cleanup pending for %s (HTTP %s)", name, exc.status)
                continue
        with db() as c:
            c.execute("DELETE FROM workspace_pvc_cleanup WHERE storage_id=%s", (storage,))


def reconcile_probe(core, batch, pid):
    with db() as c:
        probe = c.execute("""SELECT id, job_uid, expires_at<=now() AS expired
            FROM connection_probe WHERE id=%s AND status='running' FOR UPDATE SKIP LOCKED""", (pid,)).fetchone()
        if not probe:
            return
        job = None
        try:
            job = batch.read_namespaced_job("probe-" + str(pid), ns, _request_timeout=5)
        except ApiException as error:
            if error.status != 404:
                raise
            if not probe["job_uid"] and not probe["expired"]:
                try:
                    job = schedule(core, batch, probe, probe=True,
                                   timeout_seconds=current_settings(c)["probe_timeout_seconds"])
                except ApiException as create_error:
                    if create_error.status not in (400, 403, 404, 422):
                        raise
                else:
                    if job is None:
                        # Creation conflicted with an existing Job. Read it on the next pass.
                        return
        status = "failed"
        if job is not None:
            uid = str(job.metadata.uid)
            if probe["job_uid"] in (None, uid):
                conditions = {v.type for v in (job.status.conditions if job.status else []) or [] if v.status == "True"}
                if not conditions.intersection({"Failed", "Complete"}):
                    if not probe["job_uid"]:
                        c.execute("UPDATE connection_probe SET job_uid=%s WHERE id=%s", (uid, pid))
                    return
                if "Complete" in conditions:
                    status = "passed"
        c.execute("UPDATE connection_probe SET status=%s WHERE id=%s", (status, pid))


def reconcile_probes(core, batch, probes):
    for probe in probes:
        try:
            reconcile_probe(core, batch, probe["id"])
        except Exception:
            logging.exception("Could not reconcile probe %s", probe["id"])


def check_probes(core, batch, capacity=None):
    with db() as c:
        running = c.execute("SELECT id FROM connection_probe WHERE kind='servers' AND status='running'").fetchall()
    reconcile_probes(core, batch, running)
    with db() as c:
        c.execute("SELECT pg_advisory_xact_lock(%s)", (RUNTIME_ADMISSION_LOCK,))
        c.execute("DELETE FROM connection_probe WHERE expires_at<=now() AND status<>'running'")
        max_runtimes = current_settings(c)["max_runtimes"]
        analyses = c.execute("SELECT count(*) AS n FROM analysis_run WHERE status='running'").fetchone()["n"]
        probes = c.execute("SELECT count(*) AS n FROM connection_probe WHERE kind='servers' AND status='running'").fetchone()["n"]
        probe_capacity = max_runtimes - analyses
        if capacity is not None:
            probe_capacity = min(probe_capacity, capacity)
        if probe_capacity <= probes:
            return
        # Commit reservations before calling Kubernetes so another controller sees them.
        admitted = c.execute("""UPDATE connection_probe SET status='running' WHERE id IN (
            SELECT id FROM connection_probe WHERE kind='servers' AND status='queued' AND expires_at>now()
            ORDER BY expires_at,id LIMIT %s FOR UPDATE SKIP LOCKED) RETURNING id""",
            (probe_capacity - probes,)).fetchall()
    reconcile_probes(core, batch, admitted)


def tick(core,batch):
    with db() as c:
        c.execute("SELECT pg_advisory_xact_lock(%s)", (RUNTIME_ADMISSION_LOCK,))
        running = c.execute("""SELECT id, worker_started_at IS NULL AND NOT cancel_requested
            AND NOT access_revoked AND job_uid IS NOT NULL AS observe_startup
            FROM analysis_run WHERE status='running'""").fetchall()
        probing=c.execute("SELECT count(*) AS n FROM connection_probe WHERE kind='servers' AND status='running'").fetchone()["n"]
        if len(running) + probing < current_settings(c)["max_runtimes"]:
            running += c.execute("SELECT id FROM claim_analysis()").fetchall()
    startup_pods = observe_startup_pods(core) if any(run.get("observe_startup") for run in running) else None
    for run in running:
        try:
            reconcile(core, batch, run["id"], startup_pods)
        except Exception:
            logging.exception("Could not reconcile run %s", run["id"])
    cleanup_jobs(batch)
    cleanup_workspace_pvcs(core)
    check_probes(core,batch)
    with db() as c:
        c.execute("DELETE FROM analysis_session a WHERE expires_at<=now() AND NOT EXISTS(SELECT FROM analysis_run r WHERE r.session_id=a.id AND status='running')")


if __name__=="__main__":
    config.load_incluster_config()
    core,batch=client.CoreV1Api(),client.BatchV1Api()
    while True:
        try: tick(core,batch)
        except Exception: logging.exception("controller reconciliation failed")
        time.sleep(3)

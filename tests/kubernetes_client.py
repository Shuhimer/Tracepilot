"""Send every controller request through the real Kubernetes client to a local HTTP server.

Other tests replace the client, so they cannot see how a new release validates, serializes or parses."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from threading import Thread
import time
from unittest.mock import patch
from uuid import uuid4

os.environ.update(INTERNAL_URL="http://web", WORKER_SECRET="s" * 40, MODEL_ID="model", WORKER_IMAGE="registry/worker:1",
                  RUNTIME_CLASS="gvisor", STORAGE_CLASS="fast", NO_PROXY="127.0.0.1", no_proxy="127.0.0.1")
for name in ("S3_BUCKET", "RUNTIME_PACKAGE_CACHE_PVC", "RUNTIME_ENV_CONFIG_MAP"):
    os.environ.pop(name, None)

from kubernetes import client
from kubernetes.client.exceptions import ApiException
from urllib3.exceptions import HTTPError

from service import controller

UID = "11111111-2222-3333-4444-555555555555"
STAMP = "2026-12-22T01:02:03Z"
requests, answers = [], []


class Api(BaseHTTPRequestHandler):
    def handle_any(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        requests.append({"method": self.command, "path": self.path, "type": self.headers.get("Content-Type"),
                         "body": json.loads(body) if body else None})
        code, answer, delay = answers.pop(0)
        time.sleep(delay)
        data = json.dumps(answer).encode()
        try:
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except BrokenPipeError:
            pass
    do_GET = do_POST = do_PATCH = do_DELETE = handle_any

    def log_message(self, *args):
        pass


def job(name="run-x", **status):
    # Fields that this client release does not know must not break reconciliation.
    return {"apiVersion": "batch/v1", "kind": "Job", "metadata": {"name": name, "uid": UID, "resourceVersion": "7",
            "creationTimestamp": STAMP, "futureField": {"a": 1}},
            "spec": {"template": {"spec": {"containers": [{"name": "analysis", "image": "i"}], "restartPolicy": "Never"}}, "futureField": 1},
            "status": status}


def pod(status, **metadata):
    return {"metadata": {"name": "p", "ownerReferences": [{"apiVersion": "batch/v1", "kind": "Job", "controller": True,
            "name": "run-x", "uid": UID}], **metadata}, "status": status}


def refusal(code):
    return code, {"kind": "Status", "status": "Failure", "code": code, "message": "no"}, 0


def main():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Api)
    Thread(target=server.serve_forever, daemon=True).start()
    configuration = client.Configuration()
    configuration.host = f"http://127.0.0.1:{server.server_port}"
    configuration.proxy = None
    configuration.retries = 0
    client.Configuration.set_default(configuration)
    core, batch = client.CoreV1Api(), client.BatchV1Api()

    # Exactly the manifest that the controller writes must reach the API server.
    written = []
    real = controller.ensure
    limits = {"id": "p", "cpu_millis": 1500, "memory_mib": 2048, "temporary_mib": 256, "timeout_seconds": 60}
    maps = {"RUNTIME_PIP_CONFIG_MAP": "pip", "RUNTIME_NPM_CONFIG_MAP": "npm", "RUNTIME_CA_CONFIG_MAP": "ca",
            "RUNTIME_ENV_CONFIG_MAP": "env", "RUNTIME_PACKAGE_CACHE_PVC": "cache"}
    run = {"id": uuid4(), "storage_id": uuid4()}
    team = {**run, "tool_settings": {"project_roles": {"project-1": {}}}}
    cases = [({}, run, {}), ({"S3_BUCKET": "b"}, team, {}), ({"S3_BUCKET": "b"}, run, {"profile": limits}), ({"S3_BUCKET": "b", **maps}, run, {"timeout_seconds": 900}),
             ({"S3_BUCKET": "b"}, run, {"profile": {**limits, "pip_registry": "!disabled", "npm_registry": "!disabled"}}),
             (maps, {**run, "kind": "servers"}, {"probe": True}), (maps, {**run, "kind": "runtime", "config": {}}, {"probe": True, "profile": limits})]
    for environment, target, options in cases:
        written.clear()
        requests.clear()
        with patch.dict(os.environ, environment), patch.object(
                controller, "ensure", lambda create, body: (written.append(json.loads(json.dumps(body))), real(create, body))[1]):
            answers[:] = [(201, job() if "S3_BUCKET" in environment or options.get("probe") else {"metadata": {"name": "data"}}, 0), (201, job(), 0)]
            created = controller.schedule(core, batch, target, **options)
        assert created.metadata.uid == UID and created.status.conditions is None
        assert [item["body"] for item in requests] == written, (requests, written)
        assert requests[-1]["path"].startswith("/apis/batch/v1/namespaces/analysis-runs/jobs") and requests[-1]["method"] == "POST"

    # An existing object is not an error. Other refusals keep their status.
    answers[:] = [refusal(409)]
    assert controller.ensure(batch.create_namespaced_job, {"metadata": {"name": "x"}, "spec": {"template": {"spec": {"containers": [{"name": "a"}]}}}}) is None
    for code in (400, 403, 404, 422, 500):
        answers[:] = [refusal(code)]
        try:
            batch.read_namespaced_job("x", "analysis-runs", _request_timeout=10)
            raise AssertionError(code)
        except ApiException as error:
            assert error.status == code

    # Finished and running jobs, as reconciliation reads them.
    for conditions in ([], [{"type": "Complete", "status": "True"}], [{"type": "Failed", "status": "True", "reason": "DeadlineExceeded", "lastTransitionTime": STAMP}],
                       [{"type": "FutureCondition", "status": "Unknown"}]):
        answers[:] = [(200, job(active=1, conditions=conditions, futureField=1), 0)]
        found = batch.read_namespaced_job("x", "analysis-runs", _request_timeout=10)
        assert [(item.type, item.status, item.reason) for item in found.status.conditions] == [
            (item["type"], item["status"], item.get("reason")) for item in conditions]
        assert found.metadata.deletion_timestamp is None and found.metadata.resource_version == "7"

    requests.clear()
    answers[:] = [(200, {"kind": "Status", "status": "Success"}, 0), (200, job(), 0), (200, {"metadata": {"name": "d"}}, 0)]
    controller.reconcile_cancellation(None, batch, "x", "run-x", found)
    batch.patch_namespaced_job("run-x", "analysis-runs", {"metadata": {"resourceVersion": found.metadata.resource_version},
                               "spec": {"ttlSecondsAfterFinished": 120}}, _request_timeout=10)
    core.delete_namespaced_persistent_volume_claim("d", "analysis-runs", _request_timeout=10)
    assert [(item["method"], item["body"]) for item in requests] == [
        ("DELETE", {"propagationPolicy": "Foreground", "preconditions": {"uid": UID}}),
        ("PATCH", {"metadata": {"resourceVersion": "7"}, "spec": {"ttlSecondsAfterFinished": 120}}), ("DELETE", None)], requests
    assert requests[1]["type"] in ("application/strategic-merge-patch+json", "application/merge-patch+json"), requests[1]

    # Pods in every startup state. Missing and unknown fields are normal here.
    states = {"unschedulable": {"phase": "Pending", "conditions": [{"type": "PodScheduled", "status": "False", "reason": "Unschedulable"}]},
              "image_pull_error": {"phase": "Pending", "containerStatuses": [{"name": "analysis", "image": "i", "imageID": "", "ready": False,
                                   "restartCount": 0, "state": {"waiting": {"reason": "ImagePullBackOff"}}, "futureField": 1}]},
              "worker_starting": {"phase": "Running"}, "scheduling": {"phase": "Pending"}}
    for expected, status in states.items():
        requests.clear()
        answers[:] = [(200, {"kind": "PodList", "metadata": {}, "items": [pod(status)]}, 0)]
        assert controller.observe_startup_pods(core) == {("run-x", UID): expected}, expected
        assert requests[0]["path"] == "/api/v1/namespaces/analysis-runs/pods?labelSelector=app%3Danalysis-run"
    answers[:] = [(200, {"items": [pod({"phase": "Running"}, deletionTimestamp=STAMP), pod({"phase": "Succeeded"})]}, 0)]
    assert controller.observe_startup_pods(core) == {}

    # A slow, forbidden or absent API server leaves startup details unknown.
    answers[:] = [refusal(403)]
    assert controller.observe_startup_pods(core) is None
    answers[:] = [(200, {"items": []}, 3)]
    started = time.monotonic()
    assert controller.observe_startup_pods(core) is None and time.monotonic() - started < 2.9

    requests.clear()
    answers[:] = [(200, {"items": [{"metadata": {"name": "p"}, "timestamp": STAMP, "containers": [{"name": "analysis", "usage": {"cpu": "5m", "memory": "9Mi"}}]}]}, 0)]
    metrics = client.CustomObjectsApi().list_namespaced_custom_object("metrics.k8s.io", "v1beta1", "analysis-runs", "pods",
                                                                     label_selector="app=analysis-run", _request_timeout=5)
    assert metrics["items"][0]["containers"][0]["usage"] == {"cpu": "5m", "memory": "9Mi"}
    assert requests[0]["path"] == "/apis/metrics.k8s.io/v1beta1/namespaces/analysis-runs/pods?labelSelector=app%3Danalysis-run"

    server.shutdown()
    server.server_close()
    try:
        batch.read_namespaced_job("x", "analysis-runs", _request_timeout=2)
        raise AssertionError("The server is stopped")
    except (ApiException, HTTPError):
        pass
    assert controller.observe_startup_pods(core) is None
    print("Job, volume, pod, patch, deletion and metrics requests passed through the real client.")


if __name__ == "__main__":
    main()

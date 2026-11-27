"""Verify cache-stable and shared-host workspace modes without a cluster."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from uuid import uuid4

from service import controller


def main():
    with patch.dict(os.environ, RUN_URL="http://test", RUN_TOKEN="test"):
        from service.worker import work_directory

    with TemporaryDirectory() as tmp:
        mount = Path(tmp)
        with patch.dict(os.environ, PRIVATE_WORKSPACE_MOUNT="0"):
            with work_directory(mount) as a, work_directory(mount) as b:
                (a/"same.csv").write_text("alice")
                (b/"same.csv").write_text("bob")
                assert (a/"same.csv").read_text() == "alice"
        with patch.dict(os.environ, PRIVATE_WORKSPACE_MOUNT="1"):
            with work_directory(mount) as a:
                (a/"old.csv").touch()
            with work_directory(mount) as b:
                assert a == b == mount/"project" and not list(b.iterdir())

    settings = dict(INTERNAL_URL="http://test", WORKER_IMAGE="worker", MODEL_ID="model",
                    RUNTIME_CLASS="sandbox", STORAGE_CLASS="test", WORKER_SECRET="test")
    run = {"id":uuid4(), "storage_id":uuid4()}
    for bucket in ("", "test"):
        core, batch = Mock(), Mock()
        with patch.dict(os.environ, **settings, S3_BUCKET=bucket):
            controller.schedule(core, batch, run)
        job = batch.create_namespaced_job.call_args.args[1]
        pod = job["spec"]["template"]["spec"]
        container = pod["containers"][0]
        env = {item["name"]:item for item in container["env"]}
        assert env["POD_UID"]["valueFrom"]["fieldRef"]["fieldPath"] == "metadata.uid"
        assert env["PRIVATE_WORKSPACE_MOUNT"]["value"] == "1"
        assert container["volumeMounts"][0] == {
            "name":"workspace", "mountPath":"/workspace", "subPathExpr":"tracepilot-runs/$(POD_UID)"}
        assert ("emptyDir" if bucket else "persistentVolumeClaim") in pod["volumes"][0]
    print("Workspace isolation and both Kubernetes mount specifications passed.")


if __name__ == "__main__":
    main()

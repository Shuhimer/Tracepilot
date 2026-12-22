#!/bin/sh
# Validate the target without creating workloads. Run platform.yaml first.
set -eu
: "${KUBE_CONTEXT:?set KUBE_CONTEXT to the target cluster context}"
if [ -z "${S3_BUCKET:-}" ]; then
    : "${STORAGE_CLASS:?set STORAGE_CLASS for PVC mode or S3_BUCKET for object storage}"
fi
: "${RUNTIME_CLASS:?set RUNTIME_CLASS to the sandbox RuntimeClass name}"
k() { kubectl --context "$KUBE_CONTEXT" "$@"; }

# Runs with project roles need restartable init containers.
minor=$(k get --raw /version | sed -n 's/.*"minor": *"\([0-9]*\).*/\1/p')
[ "${minor:-0}" -ge 29 ] || { echo "Kubernetes 1.29 or later is required (found minor version ${minor:-unknown})" >&2; exit 1; }
k get runtimeclass "$RUNTIME_CLASS" -o 'custom-columns=NAME:.metadata.name,HANDLER:.handler'
if [ -z "${S3_BUCKET:-}" ]; then
    k get storageclass "$STORAGE_CLASS" -o 'custom-columns=NAME:.metadata.name,DRIVER:.provisioner'
fi
k get networkpolicy isolate-runs -n analysis-runs -o name
k get resourcequota analysis-capacity -n analysis-runs -o name
for verb in get create patch delete; do
    k auth can-i "$verb" jobs.batch -n analysis-runs --as=system:serviceaccount:analysis:controller
done
if [ -z "${S3_BUCKET:-}" ]; then
    k auth can-i create persistentvolumeclaims -n analysis-runs --as=system:serviceaccount:analysis:controller
fi
k apply --dry-run=server -f deploy/service.yaml -f deploy/streams.yaml -f deploy/git-connections.yaml

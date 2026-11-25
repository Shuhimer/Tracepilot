#!/bin/sh
# Validate the target without creating workloads. Run platform.yaml first.
set -eu
: "${KUBE_CONTEXT:?set KUBE_CONTEXT to the target cluster context}"
: "${STORAGE_CLASS:?set STORAGE_CLASS to the CSI StorageClass name}"
: "${RUNTIME_CLASS:?set RUNTIME_CLASS to the sandbox RuntimeClass name}"
k() { kubectl --context "$KUBE_CONTEXT" "$@"; }

k get runtimeclass "$RUNTIME_CLASS" -o 'custom-columns=NAME:.metadata.name,HANDLER:.handler'
k get storageclass "$STORAGE_CLASS" -o 'custom-columns=NAME:.metadata.name,DRIVER:.provisioner'
k get networkpolicy isolate-runs -n analysis-runs -o name
k get resourcequota analysis-capacity -n analysis-runs -o name
for verb in get create patch; do
    k auth can-i "$verb" jobs.batch -n analysis-runs --as=system:serviceaccount:analysis:controller
done
k auth can-i create persistentvolumeclaims -n analysis-runs --as=system:serviceaccount:analysis:controller
k apply --dry-run=server -f deploy/service.yaml

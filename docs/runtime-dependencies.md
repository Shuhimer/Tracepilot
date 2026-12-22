# Restoring runtime dependencies

Each run has a disposable Python virtual environment and npm package location. Installed packages are removed when the run ends. Keep dependency manifests in the workspace if they need to be restored in a later run. The agent can restore them on request using the worker image's helper:

```sh
python /app/service/restore_dependencies.py --python requirements.txt
python /app/service/restore_dependencies.py --npm .
```

The Python helper accepts one package requirement per line and installs binary wheels only. It rejects requirements-file directives, direct URLs, local archives, and line continuations. Packages requiring source builds need an approved prebuilt wheel or a customized worker image. The configured pip registry and certificate settings apply.

The npm helper requires both `package.json` and `package-lock.json`. It copies these manifests into the disposable runtime directory and runs `npm ci --ignore-scripts`. The restored modules are available through `NODE_PATH`. Lifecycle scripts are not run, so packages requiring install scripts may need to be prepared in the worker image. Relative `file:` dependencies and npm workspaces are not copied along with the two manifests and therefore may not restore correctly. Project-local Node.js module resolution can differ from `NODE_PATH`, especially for ECMAScript modules; use a project-local installation explicitly when required, and be aware that its files will be synchronized to the workspace.

The helper runs only when explicitly invoked. Registry access still depends on the run namespace's network policy. The runtime's temporary storage must have sufficient space for the downloaded and installed packages.

Operators may set `RUNTIME_PACKAGE_CACHE_PVC` in `analysis-config` to an existing PVC in the run namespace. The controller mounts it read-only at `/opt/tracepilot/package-cache`. Place approved wheels in `wheels/` and a populated npm cache in `npm-cache/`. Pip searches the wheel directory using `PIP_FIND_LINKS`. npm receives a private copy of the cache and prefers cached packages; it may still contact the configured registry unless explicitly run offline. Cache contents must be curated by the cluster operator, and no run should have write access to this PVC. Cache integrity and freshness are the operator's responsibility.

Copying the npm cache takes time and consumes temporary storage for every run. The worker ignores symlinks and refuses non-regular files. It skips seeding if the copy would exceed 1 GiB, half the configured temporary storage, or leave less than 256 MiB of headroom, or if copying fails. In that case npm uses its normal empty private cache. Size the temporary volume for the copied cache and dependencies, or omit the npm cache for large installations. A shared wheelhouse remains read-only and is not copied.

## Profile policy and compatibility

Migration 078 adds `pip_policy` and `npm_policy` to the administrator profile API. Each accepts `standard`, `safe` or `blocked`. Omitted fields preserve their previous values on edit. See [installation policies](install-minio.md#package-installation-policies) for setup. A request to diagnose a blocked manager returns HTTP 409 before starting a pod. Testing a registry separately still uses the independent administrator probe.

The controller sets `TRACEPILOT_PIP_POLICY` and `TRACEPILOT_NPM_POLICY` from the submitted profile. The worker also reads the snapshot from the input response. Never configure policies through a shared ConfigMap. Custom images must ship the current worker and `service/package_policy.py`. The web service checks worker compatibility before returning restricted job inputs. The compatibility header only detects old images.

The worker installs guards in the disposable environment. Safe pip uses pip's internal requirement preparation API to reject direct source builds as well as index candidates. Run `python scripts/run-tests.py runtime_pip` after changing Python, pip, Node or npm versions. Blocking one manager skips its cache initialization. If both are blocked, the shared package cache is not mounted. Existing libraries and preinstalled extension directories remain available.

These settings do not change image builds, patch npm dependencies, or prevent arbitrary code from using another executable. Even an install with scripts disabled can unpack untrusted files. Keep network restrictions and image scanning enabled.

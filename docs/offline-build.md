# Building images with internal package mirrors

The image build needs Python, Debian and npm packages. Runtime registry settings do not affect image builds. For a disconnected cluster, build and scan the images on an approved connected builder, transfer them to the internal registry, and deploy their digests. Alternatively, use a BuildKit builder that can reach approved internal mirrors and has access to mirrored base images and package dependencies.

Provide custom base images containing the organization's trusted CA and, for the worker, an apt sources configuration pointing to its Debian mirror. The images must remain compatible with `python:3.12-slim` and `node:22-bookworm-slim`, respectively. Ensure the Debian, PyPI and npm mirrors contain all pinned packages, transitive dependencies and pi metadata. Pin `pi_version` to an exact version for reproducible deployments. Mirror Dockerfile frontend `docker/dockerfile:1` as needed for the BuildKit installation, or prepopulate the builder cache. The worker build also installs `npm@11.21.3` from the npm mirror.

To use the launcher with BuildKit, add this optional section to the deployment configuration. The paths refer to files on the machine running the build, outside the repository and build context.

```json
"build": {
  "web_base_image": "registry.internal/base/python:3.12-slim",
  "worker_base_image": "registry.internal/base/node:22-bookworm-slim",
  "pip_config_file": "/secure/build/pip.conf",
  "npm_config_file": "/secure/build/npmrc"
}
```

Use the normal `python scripts/launch.py ... build` command and enable BuildKit for the Docker client. Pip and npm configuration files are BuildKit secrets, mounted only for installation commands and omitted from image layers. Credentials may still appear in upstream server logs or tools' own output, so use read-only, short-lived build credentials. Do not use build arguments for credentials. BuildKit does not invalidate a cached layer when secret contents change. Use a clean builder or disable the cache when changing mirrors or validating credentials.

Manual builds use equivalent options, with image tags and secret paths replaced for the site.

```sh
docker build --target worker --build-arg WORKER_BASE_IMAGE=registry.internal/base/node:22-bookworm-slim \
  --build-arg PI_VERSION=1.7.0 --secret id=pip_config,src=/secure/build/pip.conf \
  --secret id=npm_config,src=/secure/build/npmrc -t registry.internal/tracepilot-worker:1 .
```

These build settings do not allow packages to be downloaded at runtime. Configure runtime registry access and the run namespace NetworkPolicy separately, as described in the installation guide. A fully air-gapped builder also needs all packages and the frontend in its local mirrors or cache. The npm installation fetches package metadata even when pi is pinned.

## Operator-approved runtime images

The cluster operator can map runtime profile IDs to approved worker images using the optional `RUNTIME_IMAGE_CATALOG_JSON` string in the deployment configuration's `env` object. For example, the JSON string `{"standard":"registry.internal/tracepilot-worker@sha256:...","analysis":"registry.internal/analysis-worker@sha256:..."}` maps those profile IDs to images. Encode that string as a JSON string when placing it inside the installer configuration. Use actual image digests. After updating the configuration, redeploy the controller. Images must be compatible with TracePilot's worker entrypoint and code version. Rebuild them with every release: an older worker still calculates for project roles inside its own container. The separate calculation container always uses `WORKER_IMAGE`.

The controller resolves the image from its operator-provided catalog when it creates a Job. Diagnostics use the selected profile’s image. Profiles absent from the catalog and diagnostics without a profile use `WORKER_IMAGE`. Service administrators manage profile IDs and resource settings but cannot supply an arbitrary image reference through the profile API. Changes to the catalog apply to new Jobs, including queued runs. Use registry admission policy and image signature verification to enforce your cluster's image policy.

## Operator-provided runtime environment

An operator can create a ConfigMap in `analysis-runs` with ordinary environment variables such as `TZ` and set `env.RUNTIME_ENV_CONFIG_MAP` to its name in the deployment configuration. The controller adds these entries to new analysis and runtime diagnostic Pods. Explicit controller-generated variables take precedence over ConfigMap values. The worker sets some process-specific variables, including `HOME` and `PATH`, for the disposable package environment. A ConfigMap is readable by code running in the job, so do not store credentials in it. Treat its contents as trusted cluster configuration and restrict modification to platform operators.

For analysis and runtime diagnostic Pods the controller sets `TRACEPILOT_TEMPORARY_MIB` to the selected profile's temporary storage limit, or 512 when no profile is selected. The worker uses this value to limit its copied package cache. This variable is controller-managed and overrides any value provided by the environment ConfigMap.

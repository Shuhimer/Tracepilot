# Connect an internal deployment

[한국어](site-integration.ko.md) · [Installation](install-minio.md)

Keep the TracePilot release, your private Python package and your deployment configuration separately versioned. The web process imports provider factories at startup. The controller and migration job use the PostgreSQL connection directly. Analysis workers use their existing run-scoped API credentials.

## Choose the integration points

| Setting | Default | Internal deployment |
|---|---|---|
| PostgreSQL | `env.DATABASE_URL` | Use a PostgreSQL URL with libpq options, or point `database_secret` at an existing Kubernetes Secret holding that URL. |
| Sign-in | HTTPS Basic with `USERS_JSON` password hashes | Set `env.TRACEPILOT_IDENTITY_PROVIDER` to the private identity factory. |
| People search | IDs in `USERS_JSON` | Set `env.TRACEPILOT_DIRECTORY_PROVIDER` to the private directory factory. |
| Site administrators | `env.ADMIN_USERS_JSON` | List stable, authenticated user IDs as a JSON array encoded in a string. An empty list grants no administrator access. |
| Site-wide viewers | `env.VIEWER_USERS_JSON` | Optional JSON array of user IDs with read-only access to every workspace. Administrators listed here keep administrator access. |

Each provider is optional. External sign-in alone works with an empty directory. Configure a directory to let owners select recipients for sharing. Workspace and report permissions belong to TracePilot. Department selection filters the people displayed and grants access to individual IDs.

## Package the adapters

In a private repository, expose zero-argument factories, for example `company_tracepilot.providers:identity` and `company_tracepilot.providers:directory`. They can construct your existing company SDK using environment settings and the site's trust store. Instances are shared across request threads within a web process. Use shared or signed state across replicas for browser login flows.

| Method | Contract |
|---|---|
| `authenticate(request)` | Verify the session or credential on the Flask request. Return an immutable user ID as a string on success or `None` if unauthenticated. |
| `challenge(request)` | Optional. Return a Flask response, for example a redirect to `/auth/login`. The default response for an unauthenticated external identity is HTTP 401. |
| `login(request)`, `callback(request)` | Optional handlers for GET `/auth/login` and GET `/auth/callback`. Return Flask responses. The package owns the sign-in flow, validates the callback and issues the session. |
| `search(requester_id, query, department)` | Return `DirectoryResult(users, departments)`. Each user is a `DirectoryUser(id, name, department)`. Each department is a `DirectoryDepartment(id, name)`. Import these types from `service.site_identity`. The unfiltered department value is `None`. Return up to 100 matches and the departments visible to the requester. |
| `lookup(requester_id, user_id)` | Return a matching `DirectoryUser` only if that requester may select that active user, otherwise `None`. Enforce the same visibility rules as search. |

Use the same user ID in both contracts and preserve historical IDs exactly when replacing Basic sign-in. TracePilot stores IDs on workspaces, chats, grants and reports. A changed ID would identify a different account. For OIDC, validate signatures, issuer, audience, expiry, state and nonce using the site's identity library. A provider behind a gateway must verify the gateway's credentials before accepting a forwarded identity. The web Service is also reachable internally.

Account deactivation belongs to the identity provider. Removing someone from directory search changes who can be selected for new grants. An existing grant lasts until the owner revokes it. The workspace owner can remove a stale ID from the member list, and a report owner can remove a reader and publish again.

## Build and configure

Build the standard web target from the chosen public release. In your private image repository, layer a pinned wheel and its dependencies over that web image. The following Dockerfile accepts the upstream image reference as a build argument.

```dockerfile
ARG TRACEPILOT_WEB_IMAGE
FROM ${TRACEPILOT_WEB_IMAGE}
USER root
COPY wheelhouse/ /tmp/site-wheels/
RUN python -m pip install --no-index --find-links=/tmp/site-wheels company-tracepilot==1.0.0 \
    && rm -rf /tmp/site-wheels
USER 10001
```

Import the resulting image and the standard worker image into the internal registry. Run `python3 scripts/launch.py init`, then merge the following fields into the generated config. Replace example image references and IDs with the site's values. With `database_secret`, omit `env.DATABASE_URL`. The referenced key must exist in namespace `analysis`, with the full PostgreSQL URL as its value.

```json
{
  "web_image": "registry.internal/tracepilot-web:site-1",
  "database_secret": {"name": "internal-postgres", "key": "connection-url"},
  "env": {
    "TRACEPILOT_IDENTITY_PROVIDER": "company_tracepilot.providers:identity",
    "TRACEPILOT_DIRECTORY_PROVIDER": "company_tracepilot.providers:directory",
    "ADMIN_USERS_JSON": "[\"employee-1001\"]"
  }
}
```

For database TLS, include `sslmode=verify-full` and any required `sslrootcert` path in the URL. Provide the CA at that path to the web, migration and controller containers. Keep identity and directory credentials on the web deployment. Use the site's deployment overlay for certificate mounts or additional Secret references.

```sh
python3 scripts/launch.py check
python3 scripts/launch.py deploy
python3 scripts/launch.py verify
```

Use the prebuilt images for deployment. The separate `build` action builds public targets and pushes them to the configured tags. For verification, inject either `TRACEPILOT_VERIFY_COOKIE` (a complete Cookie header value) or `TRACEPILOT_VERIFY_BEARER` (the token value) into the verifier process. Use a short-lived account credential. The check creates a workspace and verifies a file round trip. Add `--run-analysis` to exercise the worker and model.

When rotating the contents of the referenced database Secret, roll the web and controller deployments so new processes read the updated value. At each public upgrade, rebuild the private web image against the new base, run provider contract and permission checks with representative site accounts, then deploy the new image reference. Keep the previous image and compatible database backup for recovery.

# Integration API and run notifications

English | [한국어](integration-api.ko.md)

Both integrations are optional and disabled by default. Apply migration 043 before enabling webhook delivery.

## Personal, read-only API

Set `TRACEPILOT_INTEGRATION_API=true` in the web deployment and restart it. Use the same HTTPS identity and authentication as the web UI, including your site's SSO requirements. By default the API uses your site identity provider. The optional token flow below allows read-only access for scripts.

| GET | Result |
|---|---|
| `/api/v1/workspaces` | `items` containing workspace ID, name and role from the signed-in user's workspace list |
| `/api/v1/runs?limit=50` | Most recent own runs first, with `items` and `next_before`. Pass that UUID as `before` for the next page. The page size is 1–100. |
| `/api/v1/runs/{run_id}` | One matching run, or HTTP 404 |
| `/api/v1/runs/{run_id}/files` | Output paths, changes, sizes, current state and download URLs for a successful run you own |
| `/api/v1/runs/{run_id}/files/download?path=...` | Binary attachment for an exact match to the current file version. A replaced or removed output returns 409. |
| `/api/v1/publications` | IDs, workspace IDs and titles for workspace reports you published |
| `/api/v1/publications/{id}` | Current report JSON for one of your publications. Reports shared with you by others are excluded. |

Run fields are `id`, `workspace_id`, `session_id`, `status`, `created_at`, `started_at` and `finished_at`. Times are ISO 8601 or null. Run results omit inherited turns, expired chats, revoked access and other people's runs, including shared chats. Disabled routes return 404 after authentication.

For file and publication lists, use `limit` from 1 to 100 (default 50). URL-encode any non-null `next_after` value and pass it as `after` to get the next page. Download using the relative `url` in each file item. This field is null when the version is unavailable.

### Personal access tokens

1. Apply migration 045 and set `TRACEPILOT_PERSONAL_TOKENS=true` alongside the API flag in the web deployment. Configure the HTTPS gateway to forward the Authorization header to the API and redact it in logs. For SSO, ensure the directory provider can look up the requesting user and returns only active accounts. Token authentication replaces interactive login and checks the account and current workspace membership on each request.
2. Open **Personal settings → Access tokens**. Choose a name, one workspace where you can run analyses, and a lifetime of 1–90 days. Each token reads workspace metadata and your run status. Grant output files and publications separately.
3. Copy the token shown once into a secret manager. Use `Authorization: Bearer <token>` in the request header. Keep the token out of URLs and source files. The database stores only a digest.
4. Review last use and choose **Revoke token** on the same page. Creation and manual revocation appear in access history. Removing membership or downgrading to viewer deletes credentials permanently, even after a regrant. Incoming workspace owners should issue new tokens because the ownership transfer replaces their membership.

Tokens work only on the listed read routes. Expired and revoked tokens return 401. Insufficient result scopes return 403. Disabling the feature suspends token access without deleting existing credentials.

## Site-wide webhooks

Use a dedicated sender process with the application code and `DATABASE_URL`. Configure the following variables **only in the sender deployment**. Restrict outbound traffic to the approved receiver and database.

| Variable | Value |
|---|---|
| `TRACEPILOT_WEBHOOK_URL` | Fixed HTTPS receiver URL without credentials, query or fragment. Redirects are never followed. |
| `TRACEPILOT_WEBHOOK_SECRET` | High-entropy shared secret of at least 32 UTF-8 bytes, supplied via a secret manager |

1. Run `python -m service.integration_api enable` once from that environment. Only a fingerprint of the URL is saved in PostgreSQL.
2. Start `python -m service.integration_api` as a supervised process. Delivery runs outside the web server and controller. A sender restart requires the same enrolled URL.
3. To change destination, stop the sender, update its configuration, enroll again and restart it. Changing the URL discards events for the previous destination. For secret rotation, update both sides and restart the sender.
4. To stop permanently, stop senders and run `python -m service.integration_api disable` with database access. This clears pending events. Stopping the process alone leaves collection active.

A transition to `succeeded`, `failed` or `canceled` queues a JSON POST for that run across the site. Inherited turns and revoked runs are excluded. The sender rechecks chat validity and access before delivery. The body contains only `event_id`, `run_id`, `workspace_id`, `session_id`, `status` and `occurred_at`. Treat IDs as confidential metadata. No prompts, answers, file names, error messages or user-defined payloads are included.

Validate `X-TracePilot-Timestamp` as Unix seconds within a short clock tolerance. Compute HMAC-SHA256 using the UTF-8 secret over the ASCII timestamp, a single period and the **raw request body**. Compare `sha256=` plus the lowercase hex digest to `X-TracePilot-Signature` using a constant-time comparison. Deduplicate by event ID and return 2xx after acceptance.

The sender uses a five-second socket timeout and a 60-second lease. Failure triggers exponential retry from five seconds, up to eight attempts. Delivery is best effort and may repeat or arrive out of order. PostgreSQL retains up to 10,000 event slots. New events reuse slots cyclically. The running sender discards entries older than 24 hours. Deleting a run also removes its pending events.

# Integration API and run notifications

English | [한국어](integration-api.ko.md)

Both integrations are optional and disabled by default. Apply migration 054 before enabling webhook delivery.

## Personal, read-only API

Set `TRACEPILOT_INTEGRATION_API=true` in the web deployment and restart it. Use the same HTTPS identity and authentication as the web UI, including your site's SSO requirements. By default the API uses your site identity provider. The optional token flow below allows read-only access for scripts.

| GET | Result |
|---|---|
| `/api/v1/workspaces` | `items` containing workspace ID, name and role from the signed-in user's workspace list |
| `/api/v1/runs?limit=50` | Most recent own runs first, with `items` and `next_before`. Pass that UUID as `before` for the next page. The page size is 1–100. |
| `/api/v1/runs/{run_id}` | One matching run, or HTTP 404 |
| `/api/v1/runs/{run_id}/answer` | Markdown answer, failure reason and any question the run asked. `answer` is null until the run finishes. Tokens need the answer permission. |
| `/api/v1/openapi.json` | OpenAPI 3.1 description of every path and field |
| `/api/v1/runs/{run_id}/files` | Output paths, changes, sizes, current state and download URLs for a successful run you own |
| `/api/v1/runs/{run_id}/files/download?path=...` | Binary attachment for an exact match to the current file version. A replaced or removed output returns 409. To resume, send `Range` with the earlier `ETag` in `If-Range`. |
| `/api/v1/publications` | IDs, workspace IDs and titles for workspace reports you published |
| `/api/v1/publications/{id}` | Current report JSON for one of your publications. Reports shared with you by others are excluded. |

Run fields are `id`, `workspace_id`, `session_id`, `status`, `created_at`, `started_at` and `finished_at`. Times are ISO 8601 or null. Run results omit inherited turns, expired chats, revoked access and other people's runs, including shared chats. Disabled routes return 404 after authentication.

For file and publication lists, use `limit` from 1 to 100 (default 50). URL-encode any non-null `next_after` value and pass it as `after` to get the next page. Download using the relative `url` in each file item. This field is null when the version is unavailable.

### Personal access tokens

1. Apply migration 054 and set `TRACEPILOT_PERSONAL_TOKENS=true` alongside the API flag in the web deployment. Configure the HTTPS gateway to forward the Authorization header to the API and redact it in logs. With SSO, configure the account status provider. Without it the directory provider must allow active accounts to look themselves up. Token authentication replaces interactive login and checks the account and current workspace membership on each request.
2. Open **Personal settings → Access tokens**. Choose a name, one workspace where you can run analyses, and a lifetime of 1–90 days. Each token reads workspace metadata and your run status. Grant output files and publications separately.
3. Copy the token shown once into a secret manager. Use `Authorization: Bearer <token>` in the request header. Keep the token out of URLs and source files. The database stores only a digest.
4. Review last use and choose **Revoke token** on the same page. Creation and manual revocation appear in access history. Removing membership or downgrading to viewer deletes credentials permanently, even after a regrant. Incoming workspace owners should issue new tokens because the ownership transfer replaces their membership.

By default tokens work only on read routes. Expired and revoked tokens return 401. Insufficient result scopes return 403. Disabling the feature suspends token access without deleting existing credentials.

### Follow a run

The single-run GET adds `wait_reason`, `cancel_requested` and stage flags. A queued request may be waiting for a workspace, runtime capacity or an individual, workspace or organization quota. Budget warnings alone do not block work.

A personal token can also GET `/api/v1/runs/{run_id}/events`. Consume the `text/event-stream` response as status snapshots. The service sends a `status` event immediately and when a stage changes. No prompt, tool output or answer is sent. Streams end on completion or after about eight seconds. While the run is active, reconnect after the time in `retry` (2 to 5 seconds). Stop on a terminal state or access error.

These streams occupy web threads, so few can be open at once. For many clients, set up a [stream server](install-minio.md) and use `/api/v1/streams/runs/{run_id}`. It sends the same events and stays open for up to ten minutes, with a keepalive comment about every 15 seconds. The path also works without a stream server, with the limits of the web process, so a client can always use it. A stream ends within a few seconds after its token is revoked or its owner loses access, and within about 30 seconds after the account is disabled.

## Optional API actions

Apply migrations through 054 and set **all three** web flags to `true` to enable actions. These are `TRACEPILOT_INTEGRATION_API`, `TRACEPILOT_PERSONAL_TOKENS` and `TRACEPILOT_API_WRITES`. Create a new personal token with only the required checkboxes. Existing tokens keep their original access. Disabling writes suspends these permissions. Revoke tokens to remove access permanently. Site login and read-only credentials cannot submit actions.

| POST path | Permission | Body |
|---|---|---|
| `/api/v1/sessions` | Create chats | JSON containing `request_key` (UUID) and an optional `title` (1–100 characters). Returns the chat's `id` with 201, or 200 for a retry |
| `/api/v1/sessions/{session_id}/runs` | Submit and cancel runs | JSON containing `request_key` (UUID) and `prompt` (1–16,000 characters) |
| `/api/v1/runs/{run_id}/cancel` | Submit and cancel runs | No body |
| `/api/v1/workflows/{schedule_id}/runs` | Trigger workflows | JSON containing only `request_key` (UUID). Copy the schedule ID from Scheduled runs. |
| `/api/v1/files` | Upload new files | One multipart `file` with a workspace-relative filename, up to 1 GiB |

For example, POST a request to an existing chat you own in the token workspace.

```json
{"request_key":"54f0f884-49c7-44b4-b1d7-7a8b4fd79085","prompt":"Summarize the latest input file."}
```

Grant run access only to trusted callers. It allows agent execution with the chat's configured tools and connections, workspace reads and changes, and usage charges. The result download permission governs direct API downloads. API requests use normal agent mode, never an earlier web approval. Workflow triggers use the saved settings and manual run rules, including bypassing watched file checks. Both paths apply normal admission and organization limits.

Successful submission returns 202 and the run ID. Reuse the same UUID only to retry a request on the same chat or schedule. A replay returns 200 and the original ID. A different prompt for a reused chat key returns 409. Workflow deduplication lasts while both the schedule and the original run exist. A paused or busy workflow returns 409. Cancel returns the run snapshot. A queued run stops immediately. For a running job, poll until the controller finishes stopping it. Repeated cancellations have no additional effect.

Uploads create a fresh path and return 201. Existing paths and busy workspaces return 409. Check ingress upload limits and available temporary storage. Quotas apply. The access history records action IDs and token IDs. Prompts, credentials and upload contents are excluded.

### From request to answer

One token with the create chats, run and answer permissions covers the whole exchange. Only newly issued tokens can have the new permissions.

1. Create a chat with `POST /api/v1/sessions`. It starts with the same default connections and skills as a new chat in the browser.
2. Submit with `POST /api/v1/sessions/{id}/runs`. If a selected MCP server requires sign-in, the response is 409 with `sign_in_required`. Sign in once in the browser.
3. Poll the status, then read `GET /api/v1/runs/{id}/answer`. If `question` is set, send the reply to the same chat.

### Request limits

Each token can make 120 requests a minute. Beyond that the API returns 429 with `Retry-After`. Change the limit with `TRACEPILOT_API_REQUESTS_PER_MINUTE` in the web environment. A token can hold two event streams and each web process `TRACEPILOT_API_STREAMS` (default 3). A stream server allows the number in `event_streams` and 50 for each token (`TRACEPILOT_API_STREAMS_PER_TOKEN`). Further streams return 429, so poll the status instead. Opening a stream counts as a request.

## Per-user webhook subscriptions

For a single operator-approved destination with explicit consent, run `python -m service.integration_api enable-personal` in place of the site-wide enable command below. Use the same sender and credentials. Configure the same account status provider in the sender as in the web deployment if enabled. Users select **Notifications → Personal webhooks** and choose which terminal states to forward for their own runs across workspaces. Initially no user is subscribed. Clearing all boxes stops delivery. The service rechecks consent before sending. Changing the destination or switching modes clears pending events and subscriptions. Stop senders before changing modes. The two modes are mutually exclusive.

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

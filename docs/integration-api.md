# Integration API and run notifications

English | [한국어](integration-api.ko.md)

Both integrations are optional and disabled by default. Apply migration 043 before enabling webhook delivery.

## Personal, read-only API

Set `TRACEPILOT_INTEGRATION_API=true` in the web deployment and restart it. Use the same HTTPS identity and authentication as the web UI, including your site's SSO requirements. This feature adds no accounts, API keys or write operations.

| GET | Result |
|---|---|
| `/api/v1/workspaces` | `items` containing workspace ID, name and role from the signed-in user's workspace list |
| `/api/v1/runs?limit=50` | Most recent own runs first, with `items` and `next_before`. Pass that UUID as `before` for the next page. The page size is 1–100. |
| `/api/v1/runs/{run_id}` | One matching run, or HTTP 404 |

Run fields are `id`, `workspace_id`, `session_id`, `status`, `created_at`, `started_at` and `finished_at`. Times are ISO 8601 or null. Run results omit inherited turns, expired chats, revoked access and other people's runs, including shared chats. Disabled routes return 404 after authentication.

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

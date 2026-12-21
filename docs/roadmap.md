# TracePilot roadmap

English | [한국어](roadmap.ko.md)

Updated after reviewing `main` (90603da) on 2026-12-21. Priorities follow user impact and operational risk. Confirm each item's scope again before starting it.

## Done

| Area | What exists |
|---|---|
| Permissions | Site administrator and site-wide viewer; project owner, administrator, member and viewer; ownership transfer; shared access decisions (`service/authorization.py`) with role regression tests |
| Collaboration | Chats shared with a workspace and branching; members publish reports; access history with CSV and retention |
| Files | Undo a run's file changes; input versions kept; multi-select and streaming ZIP downloads; storage quotas |
| Runs | Queue position; background tab notices; personal notifications; daily and weekly schedules that can refresh a published report; queue cause and start delay diagnostics |
| Usage | Usage by user, workspace and model with CSV; monthly run and token limits; concurrent run limits; organization limits (JSON sync) |
| Integration | Read-only API on the web login session; site-wide signed (HMAC) webhook for finished runs |
| Structure and quality | File, chat action, report and console routes split out; chat search (Ctrl/Cmd + K); an isolated database per test (`scripts/run-tests.py`); five parallel CI suites plus a Pi worker check |

## Before and after deployment (do first)

1. Apply migrations 036 to 044 to a copy of the production database first. `tests/roadmap_upgrade.py` only checks an upgrade from 037 to 044, so measure the `usage_daily` backfill and lock time at real data sizes.
2. On a real cluster, check a scheduled run, a published report refresh, waiting on usage and organization limits, and webhook delivery once each.
3. Check how often each model omits usage and whether Metrics Server collects data before setting limits. Limits are looser than intended for models that omit usage.
4. Run the read-only `scripts/branch_copy_usage.sql` at a quiet time to size branch copies (deferred).

## Next priorities

### 1. Notification channels outside the app (high)

- **Now**: notices appear only in the in-app list and open browser tabs. A failed scheduled run or a waiting question goes unseen until the person signs in. The webhook goes to one site-wide receiver, with no per-person subscription.
- **Work**: per-person email (SMTP) or company messenger notices, starting with failed schedules, questions waiting for an answer and long runs that finished. Like the webhook, send only a link and the state. Send from an outbox outside the web server.
- **Done when**: a failed scheduled run sends its owner one notice, and chats whose access was revoked send none.
- **Decision needed**: whether email or a messenger comes first.

### 2. Integration API authentication and scope (high)

- **Now**: `/api/v1` authenticates only with the web login cookie, which scripts and BI tools struggle to use behind company SSO. It only lists workspaces and run states.
- **Work**: per-person read-only access tokens (expiry, revocation, last use, recorded in access history). Then add result file listing and download, and published reports. Consider a write API (requesting runs) only after usage limits and auditing have proven themselves.
- **Done when**: a token downloads my run's result files, and the same token loses access as soon as workspace access is revoked.

### 3. Webhook and operational visibility (medium)

- **Now**: webhook delivery is best effort, with 10,000 rotating slots, a 24-hour expiry and failures after eight attempts only written to the log. No endpoint exports service metrics to external monitoring.
- **Work**: show pending, failed and dropped webhook events on the operations page; Prometheus-format metrics (queue length, start delay, failure rate, runs waiting on limits, storage use) with example alerts.
- **Done when**: operators learn from the page and an alert when delivery stops or the queue backs up.

### 4. Close CI gaps (medium)

- **Now**: 23 of the 61 files in `tests/` are not in CI: connection settings (`connection_drafts`, `connection_help`, `personal_http`, `admin_connection_policy`), registries (`registry_*`, `live_registries`), runtime (`runtime_config`, `runtime_diagnostics`, `runtime_environment`, `runtime_pip`, `runtime_profiles`, `runtime_registry_admin`), `skills`, `skill_workflow`, `system_settings`, `site_identity`, `cancel_run`, `live_rpc` and others.
- **Work**: add the offline tests to the existing suites, and move the network-dependent `public_mcp` and `public_a2a` and the disk-heavy `large_file` to a nightly job.
- **Done when**: every test listed in `AGENTS.md` runs either on push or nightly.

### 5. Finish splitting `app.py` (medium)

- **Now**: it is down to 1,329 lines, but chats (`/sessions`), the worker's internal API (`/internal/...`), connection tests and login routes still share one file.
- **Work**: move chat routes and the internal worker API into their own modules, with one decorator for the internal token check. No behavior changes.
- **Done when**: `app.py` holds only app setup and shared hooks, and existing tests pass unchanged.

### 6. Schedule and limit follow-ups (low)

- Schedules: a monthly cycle, an optional single retry on failure, an option to run only when input files changed, and whether to allow more than one schedule per chat
- Limits: sync organizations from the company directory integration (`site-integration`) instead of JSON, a configurable time zone for the month boundary (UTC today), and estimates for models that do not report usage
- Housekeeping: review default retention for access history and notices, and remove unused screen text

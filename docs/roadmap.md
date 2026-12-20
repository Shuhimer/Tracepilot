# TracePilot roadmap

English | [한국어](roadmap.ko.md)

## Recently done

| Area | What changed |
|---|---|
| Permissions | Site administrator and site-wide viewer; project owner, administrator, member and viewer; ownership transfer; administrators outside a workspace may only view, download and delete |
| Collaboration | Chats shared with a workspace (read-only view, branching); members publish reports, and publications hide when the publisher loses edit access |
| History | Access-change history (workspace "Recent changes", console "Access history"); active jobs page |
| Files | Undo a run's file changes; input file versions kept while the chat exists; multi-select and streaming ZIP downloads |
| Runs | Queue position ("N ahead"); background tab notices when a run finishes, fails or needs a response |
| Quality | GitHub Actions checks (fast tests, permissions, uploads, downloads, notices); pinned, verified pi worker release |

## Implemented in this update

| Area | Behavior |
|---|---|
| Usage | User, workspace and model totals, CSV, monthly run and token thresholds, per-user concurrency and storage quotas |
| Chats | Ctrl/Cmd + K search, scope and status filters, pagination, notification inbox, turn usage and compaction counts |
| Access | Shared permission checks and role tests, separate file, chat action, report and admin routes |
| Automation | Daily and weekly runs, input versions at execution, cancellation on access loss, optional publication refresh on success |
| Operations | Queue reasons and startup latency, access history CSV and optional retention, translation key checks |
| Verification | Isolated test databases and parallel CI for access, files, controller, Chromium and Pi workers |

[User guide](user-guide.md) · [Organization quotas](organization-quotas.md) · [Read API and webhooks](integration-api.md)

## Deployment follow-up

1. Follow the [upgrade guide](install-minio.md) through migration 044. Verify scheduled runs and publication refresh on the target cluster.
2. Check missing model usage and Metrics Server coverage before tuning limits.
3. Run the read-only `scripts/branch_copy_usage.sql` on a replica or off-peak to measure branch copies before deciding whether to share preview storage.

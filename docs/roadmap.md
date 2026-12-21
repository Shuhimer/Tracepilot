# TracePilot roadmap

English | [한국어](roadmap.ko.md)

## Delivered through migration 059

- 053 · Account status provider and administrator cleanup queue. Schedules, tokens and notifications distinguish disabled accounts from provider outages.
- 054–055 · Scoped run, cancel, upload and workflow actions, event streams, personal webhooks, multiple schedules and template copies.
- 056 · Agent, Plan and Review modes, tasks, approvals, role-aware command palette and first-analysis walkthrough.
- 057 · Per-job object download reuse, optional deferred inputs and startup metrics. Jobs retain separate working directories.
- 058–059 · Project roles and models, parallel reviews, shared skills, report version restoration and approved branch publication.

## Deployment verification

A synthetic 036 to 059 rehearsal took 235 ms to upgrade and 301 ms to restore. Measure the maintenance window separately on a production replica.

1. Follow [Checks and recovery](verification.md) to record per-migration times, lock waits and consistent database and file recovery.
2. Verify account integration, access withdrawal, worker restart, organization limits, scheduled publication refresh, sender delivery and alerts in staging.
3. Check missing usage by model before setting limits. Budget warnings are advisory. Incomplete remote usage cannot support individual billing.
4. Measure branch costs using read-only `scripts/branch_copy_usage.sql` on a replica. Preserve user confirmation for unreferenced file removal. Audit retention defaults to unlimited and chat-linked notices follow chat lifetime.

[Accounts](account-lifecycle.md) · [Execution modes](execution-modes.md) · [Workflows](workflows.md) · [API and webhooks](integration-api.md) · [Worker inputs](runtime-inputs.md) · [Project tools](project-tools.md)

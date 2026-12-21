# TracePilot roadmap

English | [한국어](roadmap.ko.md)

This roadmap covers the release through migration 052, `main` (b081a7d), reviewed on 2026-12-21.

## Implemented

| Area | Capabilities |
|---|---|
| Operations | Queue, startup, storage and connection diagnostics, webhook delivery health, Prometheus metrics and alert examples |
| Agent experience | Stage timings, tool and A2A activity, context estimates, compaction outcomes, steering and follow-up delivery status |
| Automation | Monthly schedules, independent workflows, file version checks, optional single retry, SMTP and messenger notifications |
| Enterprise | Expiring and revocable workspace read tokens, result and publication endpoints, directory policy providers and resource allowlists |
| Collaboration | Account and project instructions, project profile defaults, reviewed skill copies, artifact comparison and reuse, Git mirror import and comparison |
| Maintenance | Separate identity, workspace, settings, chat, artifact and worker routes, shared worker credential decorator, history indexes and CI coverage checks |

## Deployment verification

1. Rehearse through migration 052 on a restored copy. Measure lock time and restore database and files to the same recovery point.
2. Verify worker restart, access withdrawal, organization limits, scheduled publication refresh, sender delivery and monitoring alerts in staging.
3. Check missing usage by model before setting limits. Budget warnings are advisory. Missing remote agent usage cannot support individual billing.
4. Run the read-only `scripts/branch_copy_usage.sql` on a replica before deciding whether to share preview storage between branches. Keep user confirmation for unreferenced file removal.

## Next priorities

### 1. Departed and deactivated accounts (high)

- **Now**: personal tokens check the directory on every use, but scheduled runs (`service/schedules.py`) and external notices (`service/notification_sender.py`) do not. A departed person's schedules keep running, spending usage, refreshing published reports and sending notices. Only a site administrator can transfer projects such a person owned, and no page lists them.
- **Work**
  1. Check the directory just before a scheduled run starts and before a notice is sent. When the account is gone, stop the schedule and record why (when the directory is unavailable, skip and retry later).
  2. An "Owner needs review" list in the console: projects, schedules and published reports whose owner is no longer in the directory, with transfer or delete actions for site administrators.
  3. Mark members missing from the directory, let managers remove them in one step, and record it in access history.
- **Done when**: schedules, notices and tokens of an account removed from the directory stop before their next run, and administrators clear the remaining projects from one page.

### 2. Run the release rehearsal (high)

- **Now**: [Checks and recovery](verification.md) describes the procedure, but no upgrade from 036 to 052 on real data has been recorded. The daily extended checks (`extended.yml`) have no runs yet.
- **Work**: run the extended checks once by hand, rehearse on a production copy, and record per-migration time, lock waits and recovery time under Deployment verification.
- **Done when**: the maintenance window and rollback steps can be set from measured numbers.

### 3. Navigation and guide refresh (medium)

- **Now**: the shared page shell now carries 26 links (tokens, library, instructions, workflows, Git, costs, monitoring and more). The README screenshot dates from 2026-12-02 and shows none of the recent features.
- **Work**: group menus for people, project managers and operators; a first-analysis walkthrough for new users; refresh screenshots and the user guide. Add automated accessibility checks (keyboard order, labels, contrast) to the browser tests.
- **Done when**: each role reaches its common tasks within two steps, and accessibility checks run in CI.

### 4. Run request API (medium)

- **Now**: personal tokens are read only. Usage and organization limits, cost warnings and access history are in place, so the prerequisites for a write API are met.
- **Work**: a `run` scope for tokens, request-key de-duplication, requesting a run in an existing chat and reading its state, limit waiting reasons in the response, and API runs marked in access history.
- **Done when**: an external tool that sends the same request twice gets one run, and limits and permissions apply exactly as for web requests.

### 5. Needs its own design first (low)

- More than one schedule per chat
- Writing to remote Git (pushing branches, proposing changes): credential storage and an approval flow come first
- Revisit the default retention for access history (forever today) and in-app notices

[Workflows and result history](workflows.md) · [Instructions, skills and Git](project-tools.md) · [External notifications](external-notifications.md)

[Monitoring](monitoring.md) · [Cost estimates](costs.md) · [Organization policies](organization-quotas.md) · [API and webhooks](integration-api.md) · [Checks and recovery](verification.md)

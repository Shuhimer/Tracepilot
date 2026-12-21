# TracePilot roadmap

English | [한국어](roadmap.ko.md)

This roadmap covers the release through migration 052.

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

## Future decisions

Multiple schedules per source chat, write APIs and Git write access need separate permission and audit decisions. Access history has no automatic expiry unless configured by an administrator. Inbox notices follow the source chat lifecycle.

[Workflows and result history](workflows.md) · [Instructions, skills and Git](project-tools.md) · [External notifications](external-notifications.md)

[Monitoring](monitoring.md) · [Cost estimates](costs.md) · [Organization policies](organization-quotas.md) · [API and webhooks](integration-api.md) · [Checks and recovery](verification.md)

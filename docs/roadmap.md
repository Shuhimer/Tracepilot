# TracePilot roadmap

English | [한국어](roadmap.ko.md)

Next priorities come from a review of `main` (c081221) on 2026-12-22.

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

## Next priorities

### 1. Approve file edits in Review mode (high)

- **Now**: Review mode holds only deletions for approval. New and overwritten files apply as soon as the run succeeds. Deletion decisions are not recorded in access history.
- **Work**: hold a review run's additions, edits and deletions as one change set. Show a diff per file, let the person apply or discard some or all of it, and mark files changed since the run as conflicts. Record decisions in access history.
- **Done when**: no workspace file changes before approval, and the existing undo can reverse an applied set.

### 2. Request to answer through the API (high)

- **Now**: the API can request a run, but cannot read the answer text or create a chat. An analysis that writes no file returns no result. Tokens have no request rate limit. The default web setup handles 16 requests at once, and each status stream holds one thread for about 8 seconds.
- **Work**: answer reading and chat creation under separate token scopes, per-token limits with 429 and `Retry-After`, a cap on concurrent streams, and an OpenAPI description.
- **Done when**: one token can create a chat, run it and receive the answer, and one busy token cannot block the web pages.

### 3. Controller throughput and fault isolation (high)

- **Now**: the controller starts one run per loop and sleeps 3 seconds between loops. It checks the accounts of running jobs one at a time. Up to 32 schedules share one transaction, which calls the external account provider while holding workspace locks. A slow provider delays both run starts and file work.
- **Work**: fill every free slot in a loop; move account checks outside locks with a deadline and a short cache; use one transaction per schedule. Add a load test with 100 queued runs and a slow provider.
- **Done when**: file work does not wait on locks when the provider takes 5 seconds, and free slots fill within a loop or two. Disabled accounts stay blocked as they are today.

### 4. Analysis quality evaluation (medium)

- **Now**: tests check features, not whether answers are correct. Nothing shows whether a new model, instruction, skill or project role improved results.
- **Work**: build sample data and questions with known answers, then compare accuracy, failure rate, time and estimated cost by model and profile. Collect ratings on answers (helpful or wrong, with a reason) as candidates for new samples.
- **Done when**: administrators can see a comparison with the current settings before changing the default model or instructions.

### 5. Broader Git proposals (medium)

- **Now**: a proposal holds one existing text file; new files and deletions are not supported. An operator must run a command after approval. If the push succeeds but the database save fails, retries stop because the branch already exists.
- **Work**: multi-file proposals, new files and deletions, a separate sender process for approved proposals, and retries that finish when the remote branch already holds the same content.
- **Done when**: changes to several files publish as one commit, and an interrupted publication retries without manual cleanup. Write credentials stay outside the web app and workers.

### 6. Operating defaults and automated checks (medium)

- **Now**: the default manifest runs one web replica without a liveness probe or resource requests and limits. CI has no dependency or image vulnerability scan. Accessibility checks focus on the shared shell and command palette.
- **Work**: an example setup with two web replicas and a disruption budget; vulnerability scans and dependency update proposals; accessibility checks for chat, files, schedules and console pages.
- **Done when**: web deployments do not interrupt requests, and CI fails on a severe vulnerability or accessibility regression.

[Accounts](account-lifecycle.md) · [Execution modes](execution-modes.md) · [Workflows](workflows.md) · [API and webhooks](integration-api.md) · [Worker inputs](runtime-inputs.md) · [Project tools](project-tools.md)

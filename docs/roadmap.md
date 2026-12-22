# TracePilot roadmap

English | [한국어](roadmap.ko.md)

All 16 items from the 2026-12-22 review and the items added since are implemented, through migration 078. What remains is to check them in a real environment and use the results to order the next work.

## Delivered through migration 078

- 053 · Account status provider and administrator cleanup queue
- 054–055 · Scoped API actions, event streams, personal webhooks, multiple schedules and template copies
- 056 · Agent, Plan and Review modes, tasks, approvals and the command palette
- 057 · Object download reuse, optional deferred inputs and startup metrics
- 058–059 · Project roles and models, shared skills, report version restoration and Git branch proposals
- 060 · Saving changes to a skill from a chat, default tools for new chats and reasons for agent failures
- 061 · Continuing failed runs, answer-first run view and approval of file changes in Review mode
- 062 · MCP tool lists with allow, ask first or block for each tool
- 063 · Skill versions and comparison, attached files, trials and project-wide use
- 064 · Administrator catalog of MCP servers and per-user OAuth sign-in
- 065 · Long A2A tasks, shared context and files, card import and a calculation tool for roles
- 066 · API from creating a chat to reading the answer, request limits and an OpenAPI description. The controller looks up accounts outside locks and fills free slots in one cycle
- 067 · Answer ratings, samples with known answers and comparison of two settings
- 068 · Git proposals with several files, additions and deletions, and a sender that retries safely
- No migration · Web replicas and rolling updates, probes and resource defaults, weekly vulnerability scans and accessibility checks of 25 screens
- No migration · Role calculations in a container of their own, as another user, without network access and with only the files they receive. Requires Kubernetes 1.29 or later
- 069 · Large uploads in parts that continue after a lost connection, and downloads that can be resumed
- 070 · 30 built-in quality samples, repeated comparisons with combined results, the likelihood of a chance difference and stopping remaining runs
- 071 · Selected files shared with administrators in an answer report. Only administrators can use samples made from reports
- No migration · An optional stream server for API events, with up to 1,000 streams at once and one shared status query
- 072 · GitHub pull requests for approved Git proposals, with their checks, reviews and merge status
- 073 · Git repositories connected by the workspace owner with a key pair for each workspace, and git commands in runs whose pushes become change proposals
- 074 · Repositories on any Git server with SSH, mounted as the repo folder of the workspace and of every run, with fingerprint confirmation for new servers
- 075 · Internal Git servers managed by administrators in the system settings
- 076 · Fingerprints of Git servers confirmed once by administrators for all workspaces
- 077 · Verified upload parts, protection for interrupted uploads, preservation of Git files, checks on proposal retries and conflict detection for edited reports
- 078 · Per-profile pip and npm installation policies and worker compatibility checks

## Check before production

Automatic tests use mock model, MCP, A2A and OAuth servers and a test database. The following has not been checked in a real environment.

1. **Database**: follow [Checks and recovery](verification.md) on a production replica to record migration times through 078, lock waits and consistent database and file recovery. Applying 036–077 to a nearly empty test database took 0.35 seconds, which says nothing about real data.
2. **External connections**: use at least one real OAuth MCP server and one long-running A2A agent to check sign-in, token renewal, questions and replies.
3. **Cluster**: deploy with two replicas and check that large uploads and downloads continue, that event streams and runs survive a rollout, and that pages open while a node drains. With a stream server, check through the Ingress that events arrive without delay and that clients reconnect after a rollout. Adjust resource defaults to measured use. Also run one analysis with a project role, and check that a calculation returns and the Job finishes.
4. **Git sender**: connect a test repository from a workspace, register its key on the Git server you use, and run git commands in a chat on the cluster. Create a branch on the real Git server with a least-privilege key, and confirm that the key cannot write to the default branch. With a GitHub App, open one pull request on a test repository, follow it until it is merged, and check which workflows start.
5. **Image scan**: the web image and Python dependencies pass. The worker image scan fails on vulnerabilities in `tar` 7, which npm bundles. The latest npm 12 includes the same version, so raise the version in the Dockerfile once a fixed npm is released. Until then, allow only trusted package registries.
6. **Earlier checks**: verify account integration and access withdrawal, organization limits, scheduled publication, external delivery and alerts. Measure branch costs with read-only `scripts/branch_copy_usage.sql`.

## Next priorities

| Order | Item | Why |
| --- | --- | --- |
| 1 | Real failure cases | The 30 built-in samples use invented data. Comparing settings on your own questions needs 30 or more failures that people share. Reports can now include files, so tell people how to report and collect samples |

Reorder these items after looking at the measurements below.

## Measuring results

Do not collect prompts, tool arguments or answer text.

- Time from first sign-in to first successful run
- Share of failed runs completed by continuing, and share stopped by the call limit
- Test and call success rates for MCP and A2A connections, and the share of connections actually called
- Number of shared skills used by two or more people, and the share on the latest version
- Share of answers rated helpful by model, and the number of ratings

[Accounts](account-lifecycle.md) · [Execution modes](execution-modes.md) · [Workflows](workflows.md) · [API and webhooks](integration-api.md) · [Worker inputs](runtime-inputs.md) · [Project tools](project-tools.md)

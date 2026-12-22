# TracePilot roadmap

English | [한국어](roadmap.ko.md)

Next priorities come from a review of `main` (ba5b44e) on 2026-12-22, focused on usability and on how people use skills, MCP and A2A.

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

This review followed the path a person takes: first analysis, connecting tools, writing and sharing skills, and recovering from a failed run. Most connection and sharing features exist. What is missing is a way to see what is connected, what it can do and why it failed, so that comes before new features.

| Stage | Items | Why |
| --- | --- | --- |
| 1. Fix now | 1–3 | Small fixes for actions that are blocked or misreported today |
| 2. Dependable runs | 4–7 | Prevent lost work in long runs and control what external tools may do |
| 3. Team reuse | 8–11 | Move skills, MCP and A2A from one person's setup to the whole team |
| 4. Platform | 12–16 | Integration, throughput, quality measurement and operations |

### Stage 1 · Fix now

#### 1. Save a revised skill from chat (high)

- **Now**: the built-in `skill-creator` says it can revise existing skills, but saving a draft with an existing name always returns 409. Its description also appears in English in the Korean interface.
- **Work**: when the name matches one of the person's own skills, show the differences and offer to overwrite it or save under another name. Translate built-in skill descriptions.
- **Done when**: a person can revise a skill in chat, save it and use it in the same chat.

#### 2. Default tool selection per chat (high)

- **Now**: a new chat starts with every available MCP server, A2A agent and project role selected. Exposure defaults to `direct`, so the model receives tool definitions from every server. Each added connection makes requests larger, and data can reach a server the person did not intend to use. Existing chats do not pick up new connections or mention them. The composer does not show which tools are selected, and searching with `@` for an agent that is off only says "No matching items."
- **Work**: add a "use in new chats" setting per connection for people and projects. Show the number and names of selected connections in the composer. List agents that are off in `@` suggestions so they can be turned on there, and include MCP servers. After saving a connection suggested in chat, return to that chat with it turned on.
- **Done when**: people can tell which external connections a request may use without opening settings, and one click makes a new connection available in the current chat.

#### 3. Agent failure causes (medium)

- **Now**: when an agent called with `@agent:` fails, the run continues with the other answers. However, the server's explanation is dropped, and both the screen and the model receive only `HTTP 502`. People cannot tell an authentication error from a timeout or a remote rejection. Failed model calls by project roles look the same.
- **Work**: distinguish authentication, limits, timeouts and remote rejection, and pass the cause and next step to both the screen and the model. When withdrawn access or the call limit stops a run, show that reason instead of an HTTP number.
- **Done when**: if one of three agents fails authentication, the other two answers appear along with the cause and next step for the third.

### Stage 2 · Dependable runs

#### 4. Continue a failed run (high)

- **Now**: a failed or canceled run discards its file changes and conversation state. Its progress stays on screen, but the model does not know about it on the next request. Runs are fixed at 40 model calls, including A2A calls, and reaching the limit only tells the person to split the request. A conversation state above 5 MB fails after the work is done. "Reuse prompt" is the only way to start again.
- **Work**: keep files from a failed run as unapplied changes with an expiry, for the person to review and apply or discard. Add a button that continues from the last good point. Let administrators set the call limit per profile, and have runs wrap up as they approach it. Reduce saved conversation state before it reaches its limit, or warn before the run if that is not possible.
- **Done when**: a run stopped by the call limit can finish without starting over, and unreviewed partial results never reach the workspace.

#### 5. Answer-first run display (high)

- **Now**: each tool call adds a command block and an output block between parts of the answer. Four commands add eight blocks and push the conclusion down, more so on phones. Errors the agent already recovered from look like final errors. MCP calls show only `mcp__server__tool`, not what was requested.
- **Work**: for finished runs, show the answer first and fold the process into one line such as "6 steps · 2 external calls". While running, describe the current step in plain language. For MCP and A2A calls, show the connection, tool, arguments with secrets masked, and duration.
- **Done when**: the start of the conclusion is visible on a phone without scrolling, and each run shows what data went to which connection.

#### 6. MCP tool visibility and per-tool permissions (high)

- **Now**: the connection test fetches the tool list but reports only success or failure, so people cannot see what a server can do. There is no way to allow only read tools, and Review mode approves all selected packages, MCP servers and agents at once. Exposure appears only as the raw values `direct`, `deferred` and `codemode`.
- **Work**: show and store tool names, descriptions and read or write hints after a test. Set each tool to allow, ask every time or block, and enforce that in the relay for remote connections and in the worker for stdio. Require approval for new tools and changed descriptions until someone reviews them. Recommend an exposure based on the number of tools and explain it in plain language.
- **Done when**: a write tool on a read-only connection is not called even if the model requests it, with the same rules for stdio, HTTP and SSE. Read-only hints from a server are advisory and never grant permission.

#### 7. Approve file edits in Review mode (high)

- **Now**: Review mode holds only deletions for approval. New and overwritten files apply as soon as the run succeeds. Deletion decisions are not recorded in access history.
- **Work**: hold a review run's additions, edits and deletions as one change set. Show a diff per file, let the person apply or discard some or all of it, and mark files changed since the run as conflicts. Use the same storage and screen as the unapplied changes in item 4.
- **Done when**: no workspace file changes before approval, the existing undo can reverse an applied set, and decisions appear in access history.

### Stage 3 · Team reuse

#### 8. Skill versions and project defaults (high)

- **Now**: installing a library skill makes a private copy that is turned off. People are not told when a new version is approved, and their copy is not updated. Each member must also copy and turn on skills pinned to a project, so members of one project can follow different procedures. Rejected submissions give no reason or notice.
- **Work**: record the source and version of installed skills, and show the differences before updating. When a project administrator sets an approved version as a project default, apply it to members' new chats and let each person turn it off per chat. Add rejection reasons, notices and a change history for shared skills.
- **Done when**: a new member's first analysis follows the project's approved procedure without setup, and each run shows the skill versions it used.

#### 9. Skill resources and trial runs (medium)

- **Now**: a skill is a single Markdown body of up to 64 KB, so it cannot include tested scripts, report templates or reference tables. Names allow only lowercase ASCII. There is no way to try a skill before sharing it or to see how much it is used.
- **Work**: support bundles with scripts, references and templates, with checks on size, paths and executables. Add a separate display name in any language. Provide trial runs that compare results with and without the skill on sample files, plus usage counts and failure rates.
- **Done when**: another member can produce a report in the same format from an approved skill containing a template and a script, and reviewers can see every file and the trial results.

#### 10. Adding and signing in to MCP connections (medium)

- **Now**: the MCP form opens on stdio and asks for a command installed on the worker, which most people cannot answer. Authentication supports only fixed keys, so servers that require OAuth sign-in cannot be used, and everyone shares one key on a shared server.
- **Work**: let administrators maintain a reviewed list that people add from by name and description. Default manual setup to a URL and move stdio to advanced settings. Support OAuth sign-in per person, token refresh and disconnection. Warn about expired or broken connections before a run.
- **Done when**: people can connect by choosing from the list and signing in, without knowing a URL or key, and the remote server applies only their own permissions. Tokens never reach workers.

#### 11. Agent collaboration (medium)

- **Now**: people enter A2A addresses and capability names by hand; agent cards are not read. Every call starts a new conversation, so a remote agent's follow-up question cannot be answered. Only text is exchanged, and results that take longer than 50 seconds cannot be collected later. Project roles receive only the request and their instructions. Without files, history or tools, a "calculation checker" cannot recalculate the actual numbers.
- **Work**:
  - Fill in the name, capabilities, authentication and streaming support from an agent card address.
  - Store conversation and task identifiers to answer follow-up questions, and check long tasks until their results arrive.
  - Exchange only files the person selected, within a size limit.
  - Give project roles read access to selected files and an isolated calculation tool.
- **Done when**: the result of a 10-minute remote task arrives in the same chat, and answering a remote agent's question continues its task. A checking role shows calculations made from the source file.

### Stage 4 · Platform

#### 12. Request to answer through the API (high)

- **Now**: the API can request a run, but cannot read the answer text or create a chat. Tokens have no request rate limit. The default web setup handles 16 requests at once, and each status stream holds one thread for about 8 seconds.
- **Work**: answer reading and chat creation under separate token scopes, per-token limits with 429 and `Retry-After`, a cap on concurrent streams, and an OpenAPI description.
- **Done when**: one token can create a chat, run it and receive the answer, and one busy token cannot block the web pages.

#### 13. Controller throughput and fault isolation (high)

- **Now**: the controller starts one run per loop and sleeps 3 seconds between loops. It checks the accounts of running jobs one at a time. Up to 32 schedules share one transaction, which calls the external account provider while holding workspace locks. A slow provider delays both run starts and file work.
- **Work**: fill every free slot in a loop; move account checks outside locks with a deadline and a short cache; use one transaction per schedule. Add a load test with 100 queued runs and a slow provider.
- **Done when**: file work does not wait on locks when the provider takes 5 seconds, and free slots fill within a loop or two. Disabled accounts stay blocked as they are today.

If heavy use already causes long queues, do item 13 before stage 2.

#### 14. Analysis quality evaluation (medium)

- **Now**: tests check features, not whether answers are correct. Nothing shows whether a new model, instruction, skill or project role improved results.
- **Work**: build sample data and questions with known answers, then compare accuracy, failure rate, time and estimated cost by model and profile. Collect ratings on answers (helpful or wrong, with a reason) as candidates for new samples. Use the same samples for the skill trial runs in item 9.
- **Done when**: administrators can see a comparison with the current settings before changing the default model or instructions.

#### 15. Broader Git proposals (medium)

- **Now**: a proposal holds one existing text file; new files and deletions are not supported. An operator must run a command after approval. If the push succeeds but the database save fails, retries stop because the branch already exists.
- **Work**: multi-file proposals, new files and deletions, a separate sender process for approved proposals, and retries that finish when the remote branch already holds the same content.
- **Done when**: changes to several files publish as one commit, and an interrupted publication retries without manual cleanup. Write credentials stay outside the web app and workers.

#### 16. Operating defaults and automated checks (medium)

- **Now**: the default manifest runs one web replica without a liveness probe or resource requests and limits. CI has no dependency or image vulnerability scan. Accessibility checks focus on the shared shell and command palette.
- **Work**: an example setup with two web replicas and a disruption budget; vulnerability scans and dependency update proposals; accessibility checks for chat, files, schedules and console pages.
- **Done when**: web deployments do not interrupt requests, and CI fails on a severe vulnerability or accessibility regression.

## Measuring results

Record current values before releasing stage 1 and compare after each stage. Do not collect prompts, tool arguments or answer text.

- Time from first sign-in to first successful run
- Share of failed runs completed by continuing, and share stopped by the call limit
- Test and call success rates for MCP and A2A connections, and the share of connections actually called
- Number of shared skills used by two or more people, and the share on the latest version

[Accounts](account-lifecycle.md) · [Execution modes](execution-modes.md) · [Workflows](workflows.md) · [API and webhooks](integration-api.md) · [Worker inputs](runtime-inputs.md) · [Project tools](project-tools.md)

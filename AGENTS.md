# Development task assignment

The Codex coordinator uses the role suited to each task. Models and reasoning levels follow `.codex/agents/*.toml`. If the user specifies a model, that instruction takes precedence.

| Role | Assignment criteria |
| --- | --- |
| research | Find code, research and summarize material, and run existing frontend and backend tests |
| implementation | Features, bug fixes, and repetitive work with clear requirements and scope |
| planning | Product planning, UX decisions, contracts between features, and task sequencing |
| algorithms | Complex analysis logic, performance bottlenecks, and numerical accuracy |
| expert | Core accuracy, concurrency, or architecture issues remaining after Sol review, or work clearly requiring high complexity across layers from the outset |

Start planning and complex implementation with Sol. When escalating to Astra, provide the problem to solve, evidence already checked, and completion criteria. Report if the required model is unavailable.

## Parallel work and context

- When two or more independent research, implementation, or verification tasks exist, the coordinator assigns them to sub-agents in parallel. Handle small changes directly. Do not use a separate model call for work verified by a single local command.
- Provide each task only its goal, paths and symbols to read, file scope, and completion criteria. Default to a fresh context and share paths and summaries for searches already performed.
- Run tasks sequentially when write targets overlap or results are prerequisites. Sub-agents must not delegate again or change branches in the shared checkout. The coordinator integrates and commits.
- Return results in 5–8 lines by default, focusing on changed locations, commands and results, and remaining issues. Quote full logs only where needed to explain a failure.
- The coordinator verifies contracts and integration results. Repeat checks when inputs change or integration requires re-verification. Exclude tokens, keys, and original user data from handoffs.

## TracePilot paths and verification

- Start new features and bugs from the user-facing path. Trace web requests in `service/app.py`, chat, tabs, and previews in `service/templates/session.html` and `service/static/`, and job execution in `service/controller.py` and `service/worker.py`.
- For DB changes, add the next numbered migration in `db/` and check existing session and file read paths. For permission, sharing, or cleanup changes, check owner, shared user, and administrator paths and permission revocation.
- Install test dependencies with `pip install -r requirements-dev.txt`; `tests/smoke.py` needs `xlwt` and `pyarrow`, browser tests need Python `playwright` plus Chromium (`CHROMIUM_PATH`), and worker tests need the `pi` CLI (`scripts/install-pi.sh`).
- Run from the repository root. Verify the harness itself on Python 3.11 or newer with `python tests/dev_harness.py`. Use the relevant fast app checks among `PYTHONPATH=. python tests/charts.py`, `PYTHONPATH=. python tests/review.py`, and `PYTHONPATH=. python tests/agent_mentions.py`.
- Use `tests/smoke.py`, `tests/workspace_access.py`, and `tests/recovery.py` for end-to-end work, permissions, and recovery. Apply migrations to a dedicated test PostgreSQL first. Check browser input changes with `tests/composer_browser.py` and Chromium. Check queue positions and background completion notices with `tests/run_notice_browser.py`. For tab dragging, check moves between groups, edge splits, center merges, shared previews, and narrow screens in a real browser.
- Use `tests/branches.py` for branch lineage and workspace change notes, and `tests/memory.py` for personal and workspace memory, suggestion approval, and revocation. Use `tests/shared_chats.py` for chats shared with a workspace: read-only views, run files, branching and revocation. Use `tests/run_restore.py` for undoing a run's file changes. Use `tests/project_roles.py` for project administrator, member, viewer and site-wide viewer permissions. Use `tests/upload_locking.py` for upload concurrency: bodies are copied outside the workspace lock, and refused uploads leave no objects. Use `tests/file_uploads.py` for large uploads in parts and byte ranges, and `tests/transfer_browser.py` for transfers while the web server is replaced.
- Use `tests/held_changes.py` for file changes that wait for approval or come from failed runs, `tests/mcp_tools.py` for MCP tool permissions, `tests/mcp_oauth.py` for MCP sign-in, `tests/connection_defaults.py` for connections selected in new chats, `tests/agent_tasks.py` for long A2A tasks and role calculations, `PYTHONPATH=. python tests/calculator.py` (offline) for the isolation of role calculations, and `tests/skill_versions.py` for skill versions, files and trials.
- Use `tests/api_answers.py` for the integration API and its OpenAPI description, `tests/event_streams.py` for the stream server and its limits (`STREAM_COUNT` sets the number of streams), `tests/controller_load.py` for admission with a slow account provider, `PYTHONPATH=. python tests/kubernetes_client.py` (offline) for requests through the real Kubernetes client, `tests/quality.py` for answer ratings and setting comparisons, `PYTHONPATH=. python tests/quality_samples.py` (offline) for the answers of the built-in samples, `tests/rating_files.py` (needs Chromium) for files shared with an answer report, `tests/git_review.py` for Git proposals and the sender, `tests/github_pulls.py` for GitHub pull requests against a mock server, `tests/git_connections.py` for workspace keys, server confirmation, internal servers and fingerprints managed by administrators, the mounted `repo/` folder and pushes from runs against a real `sshd` (needs `openssh-server` and root or passwordless sudo; it creates a local user `git`), and `tests/git_runtime.py` for git commands in a Pi run. Check new screens with `tests/accessibility_browser.py` (axe-core from npm, or `AXE_PATH`).
- Use `PYTHONPATH=. python tests/endpoint_guard.py` (offline, no database) when changing how personal MCP, A2A or model endpoints are validated.
- Run the network-dependent `tests/public_mcp.py` and `tests/public_a2a.py` and disk-intensive `tests/large_file.py` separately when verifying the corresponding features. Record commands, success or failure, and coverage not checked.

## Running local roles

Project settings are available when Codex starts in a trusted checkout. To run one role separately, use Python 3.11 or newer and an authenticated Codex CLI with access to that model.

```sh
python scripts/dev_harness.py planning --dry-run
printf '%s\n' 'Find the shared workspace permission revocation path and regression tests.' | python scripts/dev_harness.py research
python tests/dev_harness.py
```

`--dry-run` displays configuration without a model call. `research` and `planning` are read-only by default. Use `research --test-workspace` for a standalone run only when tests need temporary work files. Development role models are independent of pi models selected in customer sessions.

Referenced assignment rules: [Prism development harness](https://github.com/Shuhimer/prism/blob/ff97b4f833c6f37768eda48f2a48858879ffe86f/AGENTS.md).

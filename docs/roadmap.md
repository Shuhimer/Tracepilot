# TracePilot roadmap

English | [한국어](roadmap.ko.md)

Reviewed against `main` (a631e56) on 2026-12-20. Priorities follow user impact and operational risk. Confirm each item's scope again before starting it.

## Recently done

| Area | What changed |
|---|---|
| Permissions | Site administrator and site-wide viewer; project owner, administrator, member and viewer; ownership transfer; administrators outside a workspace may only view, download and delete |
| Collaboration | Chats shared with a workspace (read-only view, branching); members publish reports, and publications hide when the publisher loses edit access |
| History | Access-change history (workspace "Recent changes", console "Access history"); active jobs page |
| Files | Undo a run's file changes; input file versions kept while the chat exists; multi-select and streaming ZIP downloads |
| Runs | Queue position ("N ahead"); background tab notices when a run finishes, fails or needs a response |
| Quality | GitHub Actions checks (fast tests, permissions, uploads, downloads, notices); pinned, verified pi worker release |

## Next priorities

### 1. Usage management (high)

- **Now**: `model_call_usage` stores prompt and cached tokens and time to first output, but no output tokens or run resource time. There is no per-user or per-workspace usage view and no limit.
- **Work**
  1. Record output tokens and per-run CPU and memory time (new migration)
  2. Console usage view by user, workspace and model over a period, with CSV export
  3. Monthly workspace and user limits, with the waiting reason shown when exceeded (administrator policy)
- **Done when**: a request over its limit does not run, the chat says why, and administrators can change the limit.

### 2. Search my chats (high)

- **Now**: shared chats are searchable in a workspace, but "All chats" on the home page has no search.
- **Work**: search by title, request text and workspace name; filter by state (running, needs answer, failed); pagination. Reuse the same access condition as shared-chat search (`READABLE_SESSION`).
- **Done when**: a chat is found among hundreds within a second, and chats whose access was revoked never appear.

### 3. One place for permission checks; split `app.py` (medium)

- **Now**: `service/app.py` is about 2,100 lines, and 66 routes each combine `accessible_storage`, `writable` and `READABLE_SESSION`. As rules grow, so does the chance of a missed check.
- **Work**
  1. Move access decisions for workspaces, chats, runs and reports into one module, and pin the role table with tests
  2. Split file, chat, report and console routes into Blueprints, step by step without behavior changes
- **Done when**: the existing permission tests (`project_roles`, `workspace_access`, `shared_chats`) pass unchanged, and new routes only use the shared decision functions.

### 4. Wider CI (medium)

- **Now**: CI runs the fast tests and six database or browser tests. `smoke`, `recovery`, `shared_chats`, `branches`, `memory`, `run_files`, `run_restore`, `upload_conflicts` and the tabs, composer and cancel browser tests are manual.
- **Work**: wrap per-test database creation in a script (for example `scripts/run-tests.py`) and add those tests as parallel jobs. Keep worker tests that need the pi CLI in a separate job.
- **Done when**: the regression tests listed in `AGENTS.md` run automatically on every push to `main`.

### 5. Scheduled runs (medium)

- **Now**: every run is started by a person.
- **Work**: daily or weekly schedules per chat, input versions fixed at run time, a notice on failure, schedules stop when access is revoked, tied to usage limits.
- **Done when**: a scheduled recurring report runs on time and refreshes its results and published report.
- **Depends on**: item 1, usage limits.

### 6. Housekeeping (low)

- Remove unused locale keys (for example "Edit and analyze", "View") and check for unused keys in `tests/locales.py`
- A retention policy for the audit log (kept forever today) and CSV export in the console
- Run `scripts/branch_copy_usage.sql` on the production database (deferred)

## Deployment notes

- Apply migrations 036 (chat sharing) and 037 (access history) for the recent features.

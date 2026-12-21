# TracePilot

TracePilot is a self-hosted web workspace where teams analyze files with a coding agent. Upload files or folders, ask a question in chat, and review the resulting charts, reports and files alongside the conversation. Analysis runs in Kubernetes Jobs using pi and Python.

[Architecture](#architecture) · [Installation guide](docs/install-minio.md) · [User guide](docs/user-guide.md) · [Enterprise integration](docs/site-integration.md) · [Roadmap](docs/roadmap.md) · [한국어 README](README.ko.md)

![TracePilot workspace with chat history on the left, a sales analysis conversation in the center, and a report preview on the right](captures/workspace-overview.png)

## Try a sales analysis

Upload the [sample sales CSV](examples/sales/sales.csv) to a workspace. Select the file with `@` in the chat and try this prompt.

> Using @sales.csv, chart total revenue by month in KRW. Show the monthly totals in a table and explain which channel contributed most to growth from January to March.

The sample contains two sales channels over three months. A quick check on the result is **KRW 1,200,000 in January and KRW 1,650,000 in March**. Open the chart beside the answer and ask for a breakdown by channel. Workspace owners can publish the finished report to selected users. [First analysis walkthrough](docs/user-guide.md#first-analysis-sales-csv)

## Working in TracePilot

- **Files and conversations.** Upload files and folders together to personal or shared workspaces. Reopen a chat or branch from a completed turn to try a different analysis. To rephrase an earlier question, choose Edit in a new branch: the chat is branched before that turn and the question is placed back in the composer. A branch links back to the turn it came from, and the source chat lists its branches. The next turn in any chat is told which workspace files were added, changed or removed since the chat last saw them, including changes made after a branch point. Each new analysis request renews the chat’s 30-day retention period. During its last 7 days a chat shows when it will be deleted and can be kept for 30 more days without a new request. Workspace files and published reports have a separate lifetime.
- **Memory.** Save short notes under My memory so later runs start with them: personal notes apply to all of your chats, and workspace notes apply to every chat in that workspace and are shared with its editors. When you ask the assistant to remember something, it proposes notes under its answer; nothing is saved until you approve it. Each scope holds up to 4,000 characters, so memory stays small in every run's prompt.
- **Agent controls.** Choose a model and reasoning level, steer a running analysis, answer a question from an extension, or queue a follow-up. Reuse a procedure as a skill and connect tools or other agents through MCP and A2A.
- **Run status.** Reopen a conversation to see whether a run is queued, preparing its environment, executing, waiting for your input, or saving results. If it fails, bring the prompt back into the composer to edit and retry.
- **Result files.** Open or download outputs from the turn that created them. File details show the model, reasoning setting, and input versions supplied to the worker. If someone later replaces an output, the original turn marks it as changed. [Run status and result files](docs/user-guide.md#run-status-and-result-files)
- **Results in context.** Preview charts, HTML reports, Markdown, and images. Drag conversation tabs into split panes to compare sessions. The shared preview follows the focused conversation.

The interface supports English, Korean, and Japanese, with light, dark, and system themes.

Press Ctrl/Cmd + Shift + P to find actions available to your role and Ctrl/Cmd + K to find earlier analyses. Ask for a plan, run the analysis directly or review proposed deletions. Set multiple schedules for one chat and refresh a published report after a successful run.

[Accounts](docs/account-lifecycle.md) · [Execution modes](docs/execution-modes.md) · [Workflows](docs/workflows.md) · [API and webhooks](docs/integration-api.md) · [Worker inputs](docs/runtime-inputs.md) · [Project tools](docs/project-tools.md) · [Organization quotas](docs/organization-quotas.md)

[Workflows and result history](docs/workflows.md) · [Instructions, skills and Git](docs/project-tools.md) · [External notifications](docs/external-notifications.md)

## Architecture

```mermaid
flowchart TD
    Browser["Browser workspace"] <-->|HTTPS| Web["Web service"]
    Web <-->|Queue, metadata and history| DB[("PostgreSQL")]
    Web <-->|Workspace files| Storage[("S3-compatible bucket or PVC")]
    Web <-->|Model API| Model["Model endpoint"]
    Web <-->|Remote tools| Tools["MCP and A2A endpoints"]
    Controller["Job controller"] <-->|Claim and reconcile runs| DB
    Controller -->|Create Job| Worker["Sandboxed worker · pi and Python"]
    Worker <-->|Run-scoped internal API: files, events and model proxy| Web
```

The web service authenticates users, checks workspace permissions and queues each request in PostgreSQL. The controller starts one Kubernetes Job per admitted run. Runs in the same workspace execute in sequence, while separate workspaces can run concurrently up to the administrator’s limit.

The worker restores the last completed conversation checkpoint and prepares workspace files in a local directory. It sends progress, model requests and results through the internal web API with a run-scoped credential. The web service connects to the selected model endpoint. After the Job succeeds, the controller commits the new file manifest and conversation checkpoint. Closing the browser leaves the run active.

With S3-compatible storage, the web service stores file objects in the bucket and the worker uses an ephemeral workspace. The manual PVC deployment uses a web storage volume and a workspace-specific runtime PVC. The installation guide covers both paths and their network and resource requirements.

Workspace owners and project administrators manage membership. Members can edit files and run analyses, while project viewers can read files. Site-wide administrators and viewers have separate roles. Chats and run histories belong to their creators. A new request renews the chat's 30-day retention period. Workspace files and published reports have separate lifetimes. [Permissions and retention](docs/user-guide.md#files-and-permissions)

## Deploy

You need Kubernetes with a sandbox RuntimeClass and a CNI that enforces NetworkPolicy, PostgreSQL, a tool-calling model with an OpenAI Chat Completions-compatible endpoint, and storage for workspace files. The installer supports MinIO and other S3-compatible storage. The installation guide covers a manual PVC deployment, image builds, HTTPS ingress and a file round-trip check. The enterprise integration guide covers SSO, directory providers and separately managed database Secrets. [Installation and operations guide](docs/install-minio.md) · [Enterprise integration](docs/site-integration.md)

After deployment, run the sales example through the configured model and a real analysis Job:

```sh
python3 scripts/launch.py verify --run-analysis
```

The check uploads the fixture, downloads the generated report, and checks the monthly totals (KRW 4,300,000 overall). It removes its temporary workspace on success and leaves it available for diagnosis on failure. Administrators can inspect worker startup diagnostics and recent run timings in **System settings**.

[Monitoring](docs/monitoring.md) · [Cost estimates](docs/costs.md) · [Checks and recovery](docs/verification.md)

## Repository

| Path | Contents |
|---|---|
| [service/](service/) | Web API and UI, controller, analysis worker, model, MCP and A2A connections |
| [db/](db/README.md) | Numbered schema migrations and job queue checks |
| [deploy/](deploy/) · [scripts/launch.py](scripts/launch.py) | Kubernetes manifests, configuration examples, installation and file round-trip verification |
| [examples/sales/](examples/sales/) | CSV for a first analysis and an example monthly report using the standard library |
| [tests/](tests/) | Feature, permission, recovery, browser, large-file and external integration regression checks |
| [.codex/](.codex/) · [scripts/dev_harness.py](scripts/dev_harness.py) | Development role and model assignments and single-role runner |

## Development checks

[TracePilot checks](.github/workflows/checks.yml) runs on pushes to `main` and pull requests targeting it. It checks JavaScript, isolated PostgreSQL workspace flows, and Chromium downloads and queue notices without deployment credentials. Make the check required in repository rules if it should block merging. Use the staging walkthrough above to validate real Kubernetes, storage and model behavior before promotion.

From the repository root, use Python 3.11 or later to check harness configuration and chart and report calculations:

```sh
python tests/dev_harness.py
PYTHONPATH=. python tests/charts.py
PYTHONPATH=. python tests/review.py
```

End-to-end checks require a dedicated PostgreSQL database, web dependencies, the real pi CLI and analysis Python packages. See the [installation guide](docs/install-minio.md) for test setup and [development instructions](AGENTS.md) for selecting checks. The pi license notice included with the worker is in [licenses/pi.txt](licenses/pi.txt).

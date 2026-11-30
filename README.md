# TracePilot

English | [한국어](README.ko.md)

The UI also supports Japanese; it detects the browser language and provides a language selector.

TracePilot is a workspace for teams to analyze files on the web and share results. Upload files or folders and request an analysis in a conversation: a Kubernetes job reads the files and runs code. Review charts and documents alongside the conversation, then publish completed table and chart reports to selected users.

| Goal | Start here |
|---|---|
| Install the source from GitHub on Kubernetes and verify login | [Installation and operations guide](docs/install-minio.md) |
| Upload files, run a first analysis, preview and share a report | [User guide](docs/user-guide.md) |
| Modify service features and choose relevant checks | [Development instructions and role harness](AGENTS.md) |

## How it works

1. The web service authenticates users and checks workspace permissions. Analysis requests enter a PostgreSQL queue.
2. The controller creates a Kubernetes Job for each run. Requests in the same workspace run sequentially; multiple workspaces run concurrently up to the configured limit.
3. The worker prepares files in a local working directory and restores the conversation history. pi analyzes them using the model and configured tools; progress and outputs are visible in the web UI.
4. Changed files and conversation history from successful runs are saved. A new analysis request extends the session by 30 days. Workspace files and published reports are retained separately from sessions.

Deployment requires PostgreSQL, file storage (an S3-compatible bucket or PVC), a model endpoint supporting tool calls, web and worker images, and Kubernetes for isolated jobs. The installer configures S3; the installation guide covers manual PVC deployment.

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

From the repository root, use Python 3.11 or later to check harness configuration and chart and report calculations:

```sh
python tests/dev_harness.py
PYTHONPATH=. python tests/charts.py
PYTHONPATH=. python tests/review.py
```

End-to-end checks require a dedicated PostgreSQL database, web dependencies, the real pi CLI and analysis Python packages. See the [installation guide](docs/install-minio.md) for test setup and [development instructions](AGENTS.md) for selecting checks. The pi license notice included with the worker is in [licenses/pi.txt](licenses/pi.txt).

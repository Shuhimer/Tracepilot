# Planning and review in chat

English | [한국어](execution-modes.ko.md)

Apply migration 056 with matching web and worker images. Choose a mode in the composer or enter a slash command on its own before typing the next request. These controls apply to interactive chat submissions. Scheduled runs and API submissions continue to use Agent mode.

| Mode | Workspace changes | Connections |
|---|---|---|
| **Agent** (`/agent`, default) | Creates, edits and removes files automatically after successful execution | Uses selected packages, MCP and agents |
| **Plan** (`/plan`) | Runs Pi without tools. The model receives conversation context, applicable instructions, memory and a sample of file names. No current workspace files are downloaded. | Uses the selected model only |
| **Review** (`/review`) | Creates and edits files automatically. Proposes file removals for review after success. | Selected packages, MCP and agents are disabled unless you explicitly allow them for this run |

## Approve a plan

1. Choose **Plan** and describe your goal. Include constraints, expected outputs, and any verification steps. The plan may contain assumptions because the model cannot inspect current file contents. Existing chat history may include material from earlier turns.
2. Check the proposed steps. **Revise plan** switches the composer back to planning. Type the change you want and send it.
3. To proceed, choose **Approve and run** on the latest completed plan. This starts one new Review run under normal permissions and quotas. The same approval cannot start a second run. Review the current tool selections before granting connections. If you changed the plan or chat, refresh and review its latest version.
4. While the worker accepts live input, steering and follow-ups keep the active run's permissions. A new submission defaults to Agent. Check the selector before sending.
5. Expand **Tasks reported by the agent** when available to review up to 40 Markdown checklist items from the answer. These are model reports. Check **Turn activity** for measured stages and verify the actual result files.

## Decide on removals

In a successful Review turn, choose **Keep file** or **Delete file** for each proposal. Doing nothing keeps the file. Only the chat owner with current edit access can decide. A changed or missing file is skipped. Open the workspace to verify. Editing or replacing files does not require confirmation. The connection checkbox covers the entire run, including any steering. Keep Kubernetes sandboxing, egress controls and tool-side permissions in place.

An approved deletion can be undone from **Run file details** while the previous version remains available and its path is free.

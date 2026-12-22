# TracePilot user guide

English | [한국어](user-guide.ko.md)

Press Ctrl/Cmd + Shift + P to find actions available to your role and Ctrl/Cmd + K to find earlier analyses. Ask for a plan, run the analysis directly or review proposed deletions. Set multiple schedules for one chat and refresh a published report after a successful run.

As the publisher, preview a previous version in report history before restoring it. A restore adds a new version at the same URL and records the action in the audit log.

[Accounts](account-lifecycle.md) · [Execution modes](execution-modes.md) · [Workflows](workflows.md) · [API and webhooks](integration-api.md) · [Worker inputs](runtime-inputs.md) · [Project tools](project-tools.md)

Upload files to a TracePilot workspace, analyze them in a conversation, and review and share the results. Available connections and features depend on your account permissions and administrator settings.

You can also start a chat before choosing a workspace. If you upload files there, TracePilot creates or uses your personal chat-file workspace. The chat header shows the destination. Uploading a file makes it available in the workspace; select it with `@` when the question needs to refer to it explicitly.

## First analysis: sales CSV

1. In **Workspaces**, enter a name and select **Create workspace**. The file explorer opens immediately. To return later, choose the space under **My workspaces** or **Shared with me**.
2. Upload the repository's example `examples/sales/sales.csv` using file selection or drag and drop. This file does not appear automatically on the TracePilot server; first prepare it on your computer.
3. Select the file and choose **Chat about selected file**, or choose **New chat in this space**. You can also type `@` in the composer to find and select a file.
4. For example, ask: `Analyze monthly sales totals and trends in @sales.csv, show a table and chart, and explain the calculation.` Select the file from the suggestions before sending.
5. Check the run status and answer. Open previews using the output buttons and check the numbers and supporting evidence. You can ask a follow-up in the same conversation, such as which month had the highest sales and what the data can tell you about why.

If no model is connected, ask your administrator about the shared default model or register a model in **My connections**.

## Run status and result files

Each turn shows its current phase and elapsed time. Reopen the conversation to check on queued work, worker preparation, execution, result saving or a question waiting for your response. After a failure, use **Reuse prompt** to append the prompt to your draft and edit it before sending.

Open **My active jobs** to find queued and running requests across your workspaces. Select a request to return to its turn. The queue estimate includes earlier work in the same workspace and the next eligible request from each other idle workspace if it arrived earlier.

Open a result filename with a preview or download the matching version. **View file details** shows the model, reasoning setting, file versions supplied to the worker and recorded changes. If another run replaces a file, the older turn indicates the change and stops offering the original download. Older runs can have incomplete timing and file history.

If a run changed files the wrong way, **Undo this run's file changes** in **View file details** puts them back the way the run found them: changed files return to their earlier version, files the run created are deleted and files it deleted come back. Files changed after the run by people or other runs are skipped and kept. Owners, administrators and members can undo while no run is working on the workspace. Earlier versions are kept by **Clean up unreferenced files** while the chat exists; once the chat expires they can be cleaned up, and a version missing from storage is listed as unavailable.

Review the list and leave only the files you want to undo checked. TracePilot skips paths that conflict with a file or folder and files whose earlier state is unknown.

## Conversations and tabs

Start questions that need no files with **New chat** on the left. Select **Personal settings** at the bottom of the sidebar or open your account at the top right. Here you can change the language and theme for this browser, open personal connections, manage skills and edit personal memory. The theme follows the system setting and can be changed to light or dark.

The interface automatically selects English, Korean, or Japanese based on your browser language, falling back to English for other languages. You can choose a language with the selector; your choice is saved in that browser.

Enter sends a message; Shift+Enter or Alt+Enter inserts a newline. Type `/` for command suggestions.

| Command | Function |
| --- | --- |
| `/model` | Select a model |
| `/reasoning` | Select a reasoning level |
| `/tools` | Configure MCP and A2A tools |
| `/skills` | Choose the skills available in this chat |
| `/skill-creator [request]` | Ask the creator to draft a reusable skill |
| `/skill:<name> [request]` | Invoke an enabled skill with optional instructions |
| `/new` | New conversation |
| `/help` | List commands |

Use `@` to find files or available agents. You can also select the model and reasoning level in the composer and choose MCP and A2A connections in **Tool settings**. When an agent asks a question, answer with the choices or your own text.

Use `+` at the top to add a conversation tab. Drag tabs between groups or to an edge to split the screen; drag to a group's center to merge. Closing a tab does not delete the conversation: reopen an unexpired conversation from **Chats**. On narrow screens, switch between **Chats** and **Preview**. Change the title using **Edit title** in the conversation.

To stop one request, select **Stop** on its chat turn. Queued requests are canceled immediately. A running request shows **Stopping…** while its worker shuts down. Later requests in the same workspace can proceed after shutdown. The next turn uses the last completed checkpoint. A stop discards the unfinished run’s workspace changes. Calls already sent to an external tool may have taken effect.

For a filename with spaces, select it from the `@` suggestions or use straight double quotes around the entire path, for example `@"Monthly sales/April totals.csv"`. Add your instructions after the closing quote.

### Find a chat

Open **Chats** or press **Ctrl+K** (**⌘K** on Mac). Enter up to 200 characters from a title, prompt or workspace name. Choose **My chats** or **Chats shared with me** and narrow the list by workspace or latest run status. **Awaiting response** finds unanswered questions. Results show 30 chats per page. Select a prompt excerpt to open the latest matching turn. Other people's shared chats open read-only.

### Schedule a recurring run

1. Open your own chat and select the clock icon (**Schedule**). Enter the recurring prompt, choose daily, weekly or monthly, and set the local time and time zone. The initial zone is UTC.
2. To refresh an existing publication, check the update option and review the readers. A successful run with a report adds a version at the same URL for the current readers. Unpublishing prevents the schedule from recreating it.
3. Select **Save schedule**. In **Scheduled runs**, check the next run, open the last result, or edit or stop the schedule. A count in the sidebar signals alerts. Review the chat before dismissing an alert. If the schedule paused, correct the chat settings and save it again.

Each chat can have multiple schedules. Each schedule uses the chat settings at submission and the workspace files available when the worker starts. Normal queue and usage limits apply. Missed occurrences are combined into one request. The next occurrence is skipped if a previous scheduled request is still queued or running. Stop future runs separately from canceling work already queued or running.

Linked schedules end when the chat expires. To continue after expiry, choose an independent workflow before the chat expires. Losing analysis permission removes the schedule even if access is restored later.

[Workflows and result history](workflows.md) · [Instructions, skills and Git](project-tools.md) · [External notifications](external-notifications.md)

## While an analysis is running

Expand run activity for elapsed times, recent tool calls and agent states. Context estimates and compaction outcomes appear when Pi supplies them. During a live run you can steer the current task or queue a follow-up and check delivery status.

Open **Notifications** to review completed, failed or canceled runs and questions that need your response, even with browser notifications disabled. Select a notice to open its turn. Use **Unread**, **Mark as read** or **Mark all as read** to manage the list. Marking a question as read does not answer it. Notices disappear when their chat expires or you lose access.

A waiting request shows **N ahead**: earlier requests in the same workspace plus other workspaces whose requests have been waiting longer. While a run is active, choose **Notify me when it finishes** and allow browser notifications to be told when it finishes, fails or needs your response while the chat tab is in the background. Without notifications the tab title gets a ● until you return. Background tabs check about every 10 seconds.

When **Send as** appears in the composer, choose **Steering** to change direction at the next opportunity, or **Follow-up** to queue work for the agent after its current work. For example, steer a sales analysis with “exclude refunded orders,” then send “create a monthly chart” as a follow-up. The chat shows whether the worker accepted each message. An accepted message can still be interrupted if the run is stopped.

When an extension asks a question, select an option, confirm, or enter your response in the chat. Respond while the analysis is active. A temporary model error may show a retry status. When a conversation approaches the model’s context limit, the agent can summarize older context and continue. You can still read the earlier turns in your chat history.

A saved conversation checkpoint has a 5 MB limit, including embedded image data. If you reach it, start a new chat in the same workspace to continue using its files.

Type `/` to see additional commands discovered from the selected packages. The list becomes available after a worker loads those packages in the conversation. To try another approach from a completed turn, choose **Branch from here**. The new chat starts with the conversation through that turn and uses the current files in the same workspace. Changes to those files are visible to both conversations. To rephrase a question instead, choose **Edit in a new branch** under its answer: the chat is branched just before that turn (or a new linked chat starts, for the first question) and the question is placed back in the composer. A branch shows **Branched from …**, which opens the source chat at the branch point, and the source chat lists its branches. If a turn's saved history is incomplete, the chat explains that it cannot branch there.

Chats are private by default. Choose **Share** above a chat, review the workspace and expiry date, then confirm with **Share with workspace** to let everyone in its workspace (viewers included), site administrators and site-wide viewers read it. Shared chats appear under **Shared chats** on the workspace page, with their result files, previews and run details. Owners, administrators and members can choose **Branch from here** on a turn to continue in a chat of their own; the branch starts with their own default model and connections, not the original owner's personal connections or skills. Only the owner turns sharing on or off. **Stop sharing**, or removing a member from the workspace, ends access at once; branches already made stay with the people who made them.

Search shared chats by title or owner ID. Use **Older chats** for the next 50 chats and **Earlier messages** for older turns. Sharing ends when the chat expires or its owner loses permission to run analyses. Restoring that permission leaves sharing off.

At the start of each turn, the assistant is told which workspace files were added, changed or removed since the chat's previous completed turn, for example by an upload, another chat, another member, or a branch whose source kept working. Files the chat wrote itself are not reported.

## Memory

Save short notes in **My memory** so later runs start with them, for example the language and format you prefer or how a column should be read. **Personal** notes apply to all of your chats. Open **Workspaces**, choose a workspace and select **Workspace memory** to manage shared notes. Each workspace you can edit has its own notes that apply to every chat in that workspace; its editors and owner can add, change and delete them, and the note shows who added it. Each scope holds up to 4,000 characters, because every run carries all notes in its prompt. The current request and files take precedence over a note.

When you ask the assistant to remember something, or state a lasting preference, it proposes notes under its answer in **Review memory suggestions**. Edit a note, choose **My memory** or the chat's workspace, and save it. Nothing is saved until you do, and a saved suggestion is marked **Saved**. Losing edit permission on a workspace removes your access to its notes; the notes stay with the workspace and are deleted with it.

## Personal skills

A skill is a reusable set of Markdown instructions. For example, you can save a procedure that checks the input columns, calculates monthly sales totals and produces a chart. It belongs to your account and can be used across workspaces.

1. In the chat, enter `/skill-creator Create a monthly sales review skill from the steps we just used`. You can also ask in your own words. With the creator enabled, the agent can propose a draft when the conversation calls for it.
2. Open the draft in the response. Review the command name, description and instructions, edit them if needed, and save. You can also create or edit a skill directly in **My skills**. Use a name such as `monthly-sales`; write the description and instructions in your preferred language.
3. Type `/skill:monthly-sales`, add a request such as `compare this quarter with the previous quarter`, and send. For contextual use, describe the task normally. The agent uses the skill description to decide whether to read its instructions.
4. Use **My skills** to set account availability. In a chat, use `/skills` or **Tool settings** to select which available skills that conversation can use. Changes apply to new requests. Queued requests keep the skill versions selected at submission.

The built-in `workspace-reports` skill guides report generation. The built-in `skill-creator` drafts skills. Each can be turned off. Personal skills in the web editor contain Markdown instructions; supporting programs or files used by those instructions must already be available to the worker or in the workspace.

## Files and permissions

Owners can use **Rename workspace** in the file explorer. The new name appears in the workspace list and sidebar.

Browse and search folders and upload or download files in a workspace. Review the destination and selected paths before uploading. If a selected path is already in the list, remove it before choosing another file with that path. When a stored file already exists, confirm replacement. If it changes before saving, upload again and review the current file. With permission, you can also create folders, rename, copy, cut, paste and delete. Files and folders can be dropped together; uploads and job outputs are limited to 1 GiB per file. Files above 5 MiB are sent in parts. After a lost connection the page tries again and continues, and stops after 5 minutes without a connection. Then choose **Upload** again. The browser reads the file in 5 MiB parts before transfer. The server verifies the SHA-256 digest of each part. After reloading the page, select the same file at the same location within 24 hours. The modification time and contents must match. When Web Crypto is unavailable, as on most plain HTTP sites, selecting the file again starts a fresh upload. Web uploads may be rejected while analysis is running in the space to avoid conflicts; retry after it finishes.

### Download files and folders

1. Open the folder containing the items you want. Use the checkboxes or Ctrl-click (⌘-click on Mac) to select individual items. To select a range, click the first item and Shift-click the last. With focus in the file list, press Ctrl+A (⌘A on Mac) to select everything in the current folder.
2. Use the toolbar or right-click a selected item. Choose **Download** for a single file in its original format or **Download ZIP** for a folder or multiple items.

If the connection is lost while you download a single file, choose **Resume** in the browser's download list. ZIP files are created for each request and cannot be resumed, so download them again.

With the file list focused, Space toggles the current item, Esc clears the selection and Shift+F10 opens the context menu.

The ZIP preserves paths relative to the current folder. For example, selecting the folder `April` and the file `summary.csv` inside `Sales` gives you `April/…` and `summary.csv` at the root of the ZIP.

Viewers can download files and ZIP archives. To rename, copy, cut or delete an item, select only that item. These actions depend on your permissions.

### Workspace access

In **Share workspace**, search for a person, select the matching account, choose its permission and save. If your site supplies departments, filter the results by department. Owners and project administrators can change permissions or remove access from the existing member list.

| Role | Allowed actions |
| --- | --- |
| Owner | Manage files and analysis and manage sharing permissions per user |
| Project administrator | Everything a member can do, plus sharing, cleanup, renaming and deleting the workspace. The owner always stays the owner and cannot be changed |
| Member | Change files and run analyses |
| View (project viewer) | View and download files in that workspace |
| Site-wide viewer | Read and download files in every workspace. Cannot change, delete or share anything and has no administrator pages. Configured by `VIEWER_USERS_JSON` |
| Site administrator | View and download files in any workspace, delete files or whole workspaces, and manage shared connections. Administrators cannot upload, rename, move or copy files in a workspace they are not a member of |

The owner can hand a workspace to one of its members in **Workspace settings → Transfer ownership**. After confirming with the workspace name, the chosen member becomes the owner and the former owner stays as an administrator, keeping their chats and runs; the new owner can change or remove that grant later. If the owner is unavailable, a site administrator can make the transfer from the same panel. Personal default spaces cannot be transferred.

Owners and administrators see the latest 20 access changes under **Recent changes** in **Share workspace**: people added, role changes and removals, ownership transfers, renames, shared chats, published reports and undone run changes, with who made them and when. Site administrators search the full record, deleted workspaces included, in **Admin console → Access history**.

Filter by UTC dates and use **Export CSV** for all matching changes across pages. The administrator workspace list also shows the count and size of historical file versions retained as run inputs, counting each stored version once and excluding current files.

**Workspaces** shows the last activity in your browser’s time zone. Creating a space, opening it as a member, downloading a file, and changes to files, conversations, analyses or sharing update the time. Viewing the workspace list and background polling leave it unchanged. Owners and project administrators can open **Workspace settings**, choose **Delete workspace** and confirm its name. Shared members can see the timestamp.

For bulk cleanup, administrators enter an **Inactive for at least (days)** filter in **Manage all storage**, review the candidates and select up to 100. Confirm the selected count. Each workspace is checked again. The results show which were removed and which were skipped, including spaces used since the list was loaded or running a job. This is a manual operation. Existing workspaces begin their first observation window when migration 023 runs.

Administrators can delete a workspace in **Manage all storage**. Check its owner and enter the workspace name to confirm. Deletion removes files, conversations, access grants and linked publications. Wait for queued or running work to finish first. If object storage is unavailable, the workspace closes and **Retry cleanup** remains available in the list. Reports whose source conversations had already expired before migration 022 may have no workspace link.

Conversations and run histories belong to the account that created them. If edit permission is revoked or reduced to view, you cannot access even your own analysis conversations in that space; queued jobs are canceled and later results from running jobs are prevented from being applied. If edit permission is restored within the retention period, you can reopen the conversations. Data already downloaded or sent to external tools cannot be recalled.

A space owner can inspect and select unused file versions for deletion under **Clean up unreferenced files**. Confirmation via a checkbox is required; versions found to be in use immediately before deletion are retained. Cleanup is deferred during analysis.

## Connections

Manage personal models and tools in **My connections**. Administrators manage connections available to all users in **Admin console → Manage shared connections**. Choose a type, enter the required address, credentials or command, pass **Test connection**, and register it. MCP supports worker stdio commands, remote Streamable HTTP, and legacy HTTP + SSE. The stdio commands must be installed in the worker image. Test again if the test expires or the configuration changes. Testing an A2A connection with a fixed capability actually invokes that capability.

Use HTTPS for personal MCP and A2A connections whenever possible. Administrators can disable HTTP, private network access or credentials over HTTP. Private addresses and credentials over HTTP also require [approval of the exact origin](install-minio.md#personal-mcp-and-a2a-connections). For `http://tools.internal:8080/mcp`, ask your administrator to approve `http://tools.internal:8080`. Personal models require public HTTPS.

In chat, ask “Register `http://tools.internal:8080/mcp` as a personal Streamable HTTP MCP server” or “Add `https://agent.example.org/rpc` as an A2A agent.” Open **Review personal connection**, verify the endpoint and transport, and enter any key in the editor. Keep keys out of chat. Run **Test connection** and register after it passes. Refresh the chat and check **Tool settings** before using the connection.

In the MCP or A2A dialog, select **?** next to the title to open **Setup guide and examples**. The instructions follow the selected transport. Select **Copy JSON** to copy the example. Press Esc to close the guide without closing the editor. To try the public example, switch to **View or edit JSON**, replace the configuration with the example and enter a display name. Keep keys outside JSON. When using Authorization, enter the key without the Bearer prefix. Public examples require outbound access and may have rate limits. On a closed network, use an approved internal shared connection.

- **MCP** checks initialization and tool discovery. After saving the Context7 example, ask for the Flask `app.route` documentation to check a tool call.
- **A2A** sends a real message and may run a configured capability. Choose a read-only operation. After saving the Immersive Commons example, select the agent with `@` and request its presentation list.

## Administrator system settings

In **Admin console → System settings → Connection policy** (`/admin/system#connections`), set the options for personal MCP and A2A connections. Shared connections and models are unaffected. Add, edit or remove trusted origins. Match the scheme, host and port exactly. Approval covers all paths on that origin for every user.

The panel checks only DNS resolution, TCP connectivity and, for HTTPS, the TLS handshake. Users still need to run **Test connection** in **My connections**. Save to replace the deployment defaults, even if the list is empty. Choose **Restore deployment defaults** to use the environment again. Changes apply to the next request and leave active streams open.

Choose **Admin console → System settings → Overview** to see the current number of running analyses, running MCP stdio connection tests, and queued jobs. Under **Runtime limits**, **Maximum concurrent runtimes** sets their combined limit across all users. For example, with a limit of four, three analyses and one running connection test fill all four slots. Additional jobs wait for a slot. Lowering the limit lets existing jobs finish. Set it to zero to pause new starts during maintenance, then raise it to resume.

Under **Runtime limits**, choose **Deployment defaults**, **On** or **Off** independently for each setting. The default follows the indicated environment variable.

- **Default model image input** (`MODEL_IMAGE_INPUT`) applies to the deployment’s default model starting with the next worker request. Registered models keep their own settings.
- **Runtime metrics collection** (`RUNTIME_METRICS_ENABLED`) changes on the next collection cycle, roughly every 30 seconds. Measuring CPU and memory still requires Kubernetes Metrics Server and permission to list pod metrics.

Set the analysis and probe deadlines independently, in seconds. Longer analysis deadlines allow more time for large files and for users to answer extension dialogs. Shorter probe deadlines release capacity sooner when a test command stalls. Saved deadlines apply when new Kubernetes Jobs are created. If another administrator saves first, review the current values before saving again.

### Usage, limits and cleanup

Open **Admin console → Operations** to check occupied slots, queued requests and the longest wait. Check the queue reasons before increasing capacity. A monthly limit will still block admission after slots become available. The 24-hour timing table shows the median and 95th percentile for recorded stages only. Offline configuration checks do not contact external services.

Open **Admin console → Usage and limits**. Choose inclusive UTC dates, filter by user, workspace or model, and choose **Group by**. **Export CSV** includes all matching pages. Daily totals survive chat expiry. A started run counts even if it fails or is canceled. **Incomplete calls** indicates missing provider counts. CPU seconds and memory in MiB·s are estimates from available samples. Short jobs may have no samples.

- **Monthly limits** apply to users and workspaces. Set a run count or token budget, or both. Users can also have a concurrent run limit. Leave an optional field blank for unlimited use, set zero to block new runs, or select **Remove limit** to clear a policy. Monthly counters reset on the first day of each UTC month.
- The queue checks both policies before starting a run. The chat shows why a request is waiting. Token limits count reported input plus output, without adding cached tokens again. Running work can exceed the budget before the next check.
- **Admin console → Storage limits** sets MiB per workspace or across all workspaces of one owner. Each current copy counts separately. Retained versions are excluded. A blank value removes a limit. Zero blocks growth. If an upload or analysis result would exceed a limit, free space or raise the limit and retry. Lowering a limit leaves existing files in place.
- Under **Access history retention**, zero keeps entries indefinitely. For a positive number of days, confirm automatic deletion and save. Cleanup permanently removes older access records. Export any required records from **Access history** first.

## Publishing and retention

When a supported report is generated, review its tables, evidence and differences from the previous publication. Owners, administrators and members publish results of their own chats in **Publish results**, choosing one or more readers by name or ID. The publisher and selected readers can open the published URL. Remove a reader and publish again to revoke their access. The publication includes tables and supporting evidence. Publishing again from the same conversation updates the content and audience at the existing URL. The publisher can restore an earlier version or unpublish it from the publishing screen. If the publisher is removed from the workspace or becomes a viewer, their reports stop opening until they regain analysis access.

Each analysis request you submit manually renews the conversation's 30-day retention period. Simply viewing it does not extend it; check expiration in **Chats**, where chats that expire within 7 days are marked. During those 7 days the chat itself shows its deletion date and **Keep for 30 more days**, which renews retention without a new request. Saved memory notes are kept when a chat expires. Workspace files and publications remain separately after the conversation expires. Publish important results or download needed files before expiration.

## Troubleshooting

- **Queued or analyzing:** Check the status and wait for completion. A job running in the same space can block uploads or cleanup.
- **Run failed:** Check the reason in the conversation, then check the model connection, input size and file permissions before retrying. An interrupted run can resume from the last completed conversation checkpoint.
- **Conversation won't open:** Check its expiration, your account, and edit permission in the shared space. Regain permission or start a new conversation if it has expired.
- **Connection test failed:** Check the address, credentials, worker command and arguments, then test again. Contact an administrator if it persists.
- **Report won't open:** Check that you are signed in to the correct account and that the publisher included your user ID. Unpublished reports cannot be opened.

## Runtime profiles

Administrators can manage runtime profiles in **System settings**. A profile sets the CPU limit, memory limit, temporary storage and maximum run duration. Optionally restrict a profile to selected workspaces. An empty workspace selection makes the profile available to all workspaces. The configured default applies where it is available. Otherwise, the service uses its existing runtime defaults. A queued run retains the profile settings captured at submission, even if an administrator later edits or deletes that profile.

When profiles are available, select one in the chat composer before submitting a request. Package installations in the run-local Python environment or npm global prefix last for that run. Keep dependency manifests in the workspace when the environment must be recreated later. Project-local installations, including `node_modules`, are workspace files and may be synchronized.

Check **Runtime environment → Package installation** at startup for the pip and npm policies. Safe mode requires Python wheels and skips npm installation scripts. If installation is blocked, use existing libraries or ask an administrator for an image with the required packages.

Ask the agent to restore dependencies from your manifests when needed. The runtime helper installs Python wheels and restores an npm lockfile without lifecycle scripts. Local npm dependencies and workspaces may require a project-local installation. See [runtime dependencies](runtime-dependencies.md) for details.

Administrators can test the configured Python and npm registries from **System settings** by entering package names. The test uses a temporary runtime and the normal runtime capacity limit. The cluster operator configures the registries, certificates and network access as described in the [installation guide](install-minio.md). Runtime registry credentials accessible inside a worker are also accessible to code executed by that worker.

In **System settings → Runtime profiles**, choose **Resource ranges** to set minimum and maximum CPU, memory, temporary storage and deadline values for all profiles. If existing profiles fall outside the new ranges, edit the listed profiles first. The ranges govern profile settings. A run without an applicable profile uses the deployment defaults.

In **System settings → Package registries → Add registry**, enter an alias and paste the registry URL alone or load a `pip.conf` or `.npmrc` file. Use only supported settings, up to 8 KiB of ASCII text, without credentials or comments. Prefer HTTPS. Reserve HTTP for trusted internal mirrors because unencrypted downloads can be altered in transit.

For an HTTP PyPI index such as `http://packages.internal:8081/pypi/simple/`, `pip.conf` may include `trusted-host = packages.internal` or `trusted-host = packages.internal:8081`. The host and any specified port must match `index-url`. Even if you omit the port or the entire setting, pip trusts only the index host on port 8081 in this example. Omit `trusted-host` for HTTPS.

The registration test uses the same generated configuration file as a runtime job, without the default package ConfigMaps or shared cache. The default worker fetches package metadata with an HTTP GET, then installs the package.

If the metadata request times out (socket timeout, HTTP 408 or HTTP 504), the worker still attempts installation. You can save only after pip or npm successfully installs the package. The configured timeout and retries apply within the remaining test time.

For other metadata errors, check the registry URL, package name and network access. If PyPI installation fails, check that the mirror has a wheel compatible with the worker’s Python version and platform. For either registry, verify that the runtime NetworkPolicy allows the registry and download hosts on their actual TCP ports.

Enter a package available on the mirror, choose **Test connection**, then **Save**. Changes require another successful test. You can also add a registry while editing a profile. Unlink all profiles before deleting a registry. Operator-managed entries are read-only.

Choose **Add profile**, enter a name and select the approved PyPI and npm registries independently. **System default** inherits the deployment setting for that package manager. **Disabled** sets pip to no-index mode or npm to offline mode. Installed packages remain available. Use cluster network policies to enforce isolation. Save and choose **Test** on the card to select this profile in diagnostics. The service assigns a UUID on creation. Open **Edit** to find the ID for an image mapping. Existing IDs stay valid.

[Monitoring](monitoring.md) · [Cost estimates](costs.md) · [Organization policies](organization-quotas.md) · [API and webhooks](integration-api.md) · [Checks and recovery](verification.md)

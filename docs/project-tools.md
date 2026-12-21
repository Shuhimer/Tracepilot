# Project instructions, skills and Git

English | [한국어](project-tools.ko.md)

## Configure how the agent works

Go to **Personal settings → Skill library → Personal instructions** for preferences that follow your account. Workspace owners and project administrators can set **Workspace settings → Project instructions** for their entire project. Each field accepts up to 3,000 characters. The worker reads both when it loads the run. Use memory for individual facts and instructions for recurring working practices. Keep credentials and private information out of instructions and shared outputs.

The project can select a default runtime profile from its assigned profiles. An explicit chat choice takes precedence, then the project default, then the site default. Availability and organization policy still apply. Jobs already in the queue keep their captured resource settings.

## Review a skill

1. Save a personal skill in **My skills**. Select it in **Skill library → Submit for review**. Review the content before submitting. The settings page sends a snapshot to the administrator.
2. A different site administrator opens **Admin console → Skill library**, inspects the instructions and approves or removes the submission. Only one approved release per name is listed. Later personal edits require another review.
3. Users can inspect the exact instructions, install a disabled copy and enable it under **My skills**. This never overwrites an existing skill. Removing a release stops new installations. Existing personal copies are independent.

## Connect a read-only Git mirror

This optional integration works offline. Prepare a complete, trusted bare repository outside the service and refresh it with your existing internal mirror job. Review the entire HEAD tree for secrets. Each member who can edit the workspace can read and import the mapped source. Any imported file is subsequently subject to normal workspace sharing.

1. Build the web target with `--build-arg WITH_GIT_MIRRORS=true` or supply a web base image containing Git. The optional build step needs a reachable Debian package mirror. Run the default build with a prebuilt Git base in an air-gapped installation.
2. Mount the bare repository read-only on every web replica at the same absolute path. Ensure UID 10001 can read it. Do not mount credentials, user-controlled repositories or writable worktrees.
3. Set the web environment variable `TRACEPILOT_GIT_MIRRORS` to a JSON object mapping workspace UUIDs to bare Git directories. For example, `{"559e06c6-f8b8-449a-b510-1d44f720d278":"/mnt/git/sales.git"}`. Restart the web replicas. Remove the mapping to disconnect.
4. In the workspace choose **Git**. Search the current HEAD and select up to 20 new regular files of up to 1 MiB each. Files go under `repo/`. Existing paths are never overwritten. Symlinks and submodules are skipped. If HEAD changes, reload the page before importing.
5. Choose **Compare with HEAD** to see line changes for UTF-8 files up to 64 KiB and 2,000 lines. This compares the current mirror tip with the workspace copy. The web process does not push, fetch or merge. Use your normal Git review process for upstream changes.

Storage quotas still apply. Mirror mounts and mappings are deployment-specific. No repository is connected by default.

## Delegate a project review

Open the workspace and choose **Project team**. Owners and project administrators can add up to 16 named roles, each with instructions and either a shared model or the deployment model. A role is a text-only model call. It receives the request and its role instructions. It has no direct workspace files, chat history or shell. Never include secrets. Organization resource grants still apply. Restrict both agent IDs and model IDs when using allowlists.

In a chat, enable the roles you want under **Tool settings**. Type @ and select one or more agents. Explicit project mentions run up to three calls in parallel. The primary agent receives replies in mention order. Duplicate mentions count once. Each call consumes the run's model-call budget and records reported token usage. Plan mode disables delegation. Review requires an explicit connection grant per run. Removing a role prevents further calls. Ordinary remote A2A agents retain their configured transport.

Managers can pin a reviewed library release in **Project team**. Editors can read the instructions and install their own disabled copy. Enable it in **My skills**. Unpinning or withdrawing the release does not change installed copies.

## Propose a Git branch

The default integration remains read-only. To enable proposals, set `TRACEPILOT_GIT_REVIEW=true` with the mirror mapping. For an existing tracked text file, choose **Compare with HEAD → Propose change**. The proposal records the mirror commit and workspace version. A different workspace owner or project administrator reviews the diff in **Change proposals** and can approve or reject it. The review shows escaped line endings. Refresh the proposal if the source or workspace file changed. Only tracked UTF-8 text up to 64 KiB and 2,000 lines is supported. Files in .github are excluded.

An operator publishes an approved proposal from a separate trusted process with Git, the application dependencies, database and storage access, the same mirror mapping, review flag and account status configuration. Set `TRACEPILOT_GIT_DESTINATION` only in this process to the matching repository's SSH or HTTPS URL. Use a narrowly scoped credential helper or SSH agent and verified host keys. Keep credentials out of the URL, web service and workers. Restrict the publisher to new tracepilot/* branches on the server. Treat proposed code as untrusted and restrict automatic CI on review branches.

```sh
python scripts/publish-change.py "$WORKSPACE_ID" "$PROPOSAL_ID"
```

The script rechecks roles, approved state, source revision and workspace blob. It creates only `tracepilot/<proposal-id>` and refuses an existing branch. Changes to the default branch require a separate Git review and merge. If interrupted during publication, verify the destination and audit history before retrying.

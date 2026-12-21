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
5. Choose **Compare with HEAD** to see line changes for UTF-8 files up to 64 KiB and 2,000 lines. This compares the current mirror tip with the workspace copy. The service does not push, fetch or merge. Use your normal Git review process for upstream changes.

Storage quotas still apply. Mirror mounts and mappings are deployment-specific. No repository is connected by default.

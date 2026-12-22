# Project instructions, skills and Git

English | [한국어](project-tools.ko.md)

## Configure how the agent works

Go to **Personal settings → Skill library → Personal instructions** for preferences that follow your account. Workspace owners and project administrators can set **Workspace settings → Project instructions** for their entire project. Each field accepts up to 3,000 characters. The worker reads both when it loads the run. Use memory for individual facts and instructions for recurring working practices. Keep credentials and private information out of instructions and shared outputs.

The project can select a default runtime profile from its assigned profiles. An explicit chat choice takes precedence, then the project default, then the site default. Availability and organization policy still apply. Jobs already in the queue keep their captured resource settings.

## Review a skill

1. Save a skill in **My skills** and choose it under **Skill library → Request approval**. You can submit its files and a trial result with it.
2. A site administrator other than the author opens **Admin console → Skill library**, reviews the changes from the current version, every attached file and the trial, then approves or rejects it. Each approval creates a version, and earlier versions remain.
3. People install an approved skill as a personal copy. **My skills** shows when a newer version is available, and each person updates their own copy.
4. Owners and project administrators can pin an approved version in **Project team** and apply it to every member's chats, with nothing to install. Each run records the skill versions it used.

## Mount a Git repository in the workspace

The owner of a workspace connects one repository under **Workspace settings → Git repository**. Its files then appear in the folder `repo/` of the workspace and of every run. Any Git server that offers SSH works: GitHub, GitLab, Bitbucket, Gitea or your own.

1. Enter the SSH address, such as `git@git.example.com:team/sales.git` or `ssh://git@git.example.com:7999/team/sales.git`, and a branch if it is not the default one. An Ed25519 key pair is created for the workspace, and its public key appears.
2. GitHub, GitLab.com and Bitbucket are recognized by their published host keys. For any other server the page shows its fingerprint. Compare it with the one that the server publishes and confirm it. The key of the workspace is not used before that.
3. Add the public key to the repository, usually under **Deploy keys** or **Access keys** in its settings. Reading is enough for the files. Allow writing only if the workspace should send change proposals. Some servers offer read-only keys only.
4. Choose **Check connection**.

**Files.** `repo/` shows the connected branch and follows it within about 5 minutes. You can browse, search, download and mention these files in a chat, and they do not use workspace storage. **Everyone who can edit files in the workspace can read them**, even without access to the repository. Viewers see only the files that were changed here.

A file that you or a run changes under `repo/` is saved in the workspace and hides the version of the repository. **Git → Change proposals** lists these changes. Propose them, or choose **Use repository version** to drop them. When a change has arrived in the branch, the copy in the workspace is removed and the file follows the repository again.

**Runs.** The repository is mounted before the analysis starts, with its history, so git commands such as `status`, `log`, `diff`, `commit` and `clone` work in `repo/`. Changed and new files are saved afterwards. Commits, branches and deletions of unchanged files are not. A run leaves the repository out and says so when its history needs more than 40% of the temporary storage of the runtime profile, or its files more than 1 GiB. Plan mode does not mount it. Submodules and Git LFS contents are not loaded, and symbolic links do not appear in the file list.

**The key.** The private key is created in the separate Git process and stored encrypted. It never appears on a page, in the logs or in a run, and the web process cannot open it. Git commands of a run go through TracePilot with the credential of the run, which ends with the run and reads only the stored copy of the branch. Register the key for one repository only. It belongs to no person, so it keeps working after the person who registered it leaves. Choose **Replace the key** after a suspected leak or a change of owner, and delete the old key on the server. After **Disconnect**, also delete it there. Protect the default branch, because a key with write access may write to every unprotected branch. TracePilot itself only creates `tracepilot/*` branches.

**Sending changes.** Nothing reaches the repository without the approval of a second person. `git push` in a run creates a change proposal, under the limits for proposals below, and the commits of the run become a single commit. A newer push from the same chat replaces an open proposal for the same files. In review mode a push needs the approval for external connections. After approval the page links to the new pull or merge request on GitHub, GitLab.com and Bitbucket, and shows the branch name for other servers.

### Turn on repository connections

Add these at the top level of the launcher configuration and deploy again:

```json
"git_connections": true,
"git_key_secret": "output of: python3 -c 'import secrets; print(secrets.token_hex(32))'",
"github_app": {"id": "12345", "key_file": "/secure/github-app.pem"}
```

- The launcher adds Git and SSH to the web image and runs one `git-connections` pod from [git-connections.yaml](../deploy/git-connections.yaml). Only this pod receives the secret. The worker image contains Git as well. Update web and worker together.
- **Keep `git_key_secret` with the recovery data.** Without it the stored keys cannot be opened, and every workspace has to replace its key.
- The pod needs outbound SSH to the Git servers. If only port 443 is open, GitHub also works as `ssh://git@ssh.github.com:443/team/sales.git`.
- **Servers on an internal network are refused until an administrator allows them** under **System settings → Git servers**, for example `git.corp.example` or `git.corp.example:7999`. Servers that an owner has already tried to connect are listed there with an **Allow** button, and their connection continues by itself. An operator can also set a fixed list, `TRACEPILOT_GIT_HOSTS` in `env`, separated by commas. After a server is removed, its repositories are no longer updated and changes are no longer sent there. The files read last stay available until the owner disconnects. An entry without a port allows every port of that server. Loopback and link-local addresses stay blocked.
- To spare owners the fingerprint check, confirm the server once under **System settings → Git servers → Server fingerprints**. Compare the fingerprints with the ones that the administrator of the server gives you. If the server changes its key later, its connections stop until an administrator checks and confirms the new one. An internal server also has to be on the list above. An operator can instead add verified lines in `known_hosts` format to `TRACEPILOT_GIT_KNOWN_HOSTS` in `env`. These servers are allowed on any network.
- `github_app` is optional and only for GitHub. A deploy key cannot open pull requests. With the [app](#open-github-pull-requests) installed on the repository, pull requests open automatically, and `TRACEPILOT_GITHUB_REPOSITORIES` is not needed.
- A mirror mapped by the operator takes precedence over a connection. To turn connections off, remove the settings, deploy again and run `kubectl -n analysis delete deployment,secret git-connections`.

## Connect a read-only Git mirror

Use this when the Git server cannot be reached over SSH, or for branches over 200 MiB. Files of a mirror are imported by hand and are not mounted.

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

Roles can compute on the CSV or text files they receive with the `calculate` tool. Each calculation runs in a container of its own, next to the worker, that exists only in runs with a project role:

- It has another OS user and no access to the workspace, the run's credentials or the agent's processes. It contains only copies of the files given to that role, up to 256 MiB in total.
- It cannot open network connections, not even to services in the same Pod.
- One calculation runs at a time, for up to 45 seconds. Its processes and files are removed before the next one starts.
- It has a memory limit of 1 GiB apart from the agent's. Running out of memory ends the calculation, not the run.

The answer still goes to the role's model and the primary agent, so choose files and models accordingly.

## Propose a Git branch

The integration is read-only by default. Set `TRACEPILOT_GIT_REVIEW=true` with the mirror mapping in the web deployment, and **Git → Change proposals** lists the files that differ from HEAD.

- Select up to 20 files under `repo/` that you edited, added or deleted after importing them, and propose them as one commit. Files must be UTF-8 text up to 64 KiB and 2,000 lines. `.github` is excluded.
- An owner or project administrator other than the author reviews the diff, with line endings shown, and approves it. If a proposed file changes in the mirror or workspace, it cannot be approved, so create a new proposal. Changes to other files do not matter.

A separate process creates the `tracepilot/<proposal-id>` branch for approved proposals. Only this process holds Git write credentials.

1. Deploy `python -m service.git_sender` based on [git-sender.example.yaml](../deploy/git-sender.example.yaml). It needs the same database, storage, mirror mapping and account status configuration as the web service.
2. In this process only, set `TRACEPILOT_GIT_DESTINATIONS` to a JSON object mapping workspace UUIDs to SSH or HTTPS URLs. Keep credentials out of the URLs. Use an SSH key with verified host keys, or a credential helper.
3. On the Git server, allow it to create only `tracepilot/*` branches. Treat proposed code as untrusted and restrict automatic CI on these branches.

The sender rechecks the roles and account status of the author and reviewer. A proposal always produces the same commit, so an interrupted attempt repeats automatically. Connection problems are retried up to 10 times at growing intervals. Lost access or a different branch with the same name stops the attempts. The proposal shows the reason, and a reviewer can try again. Merging into the default branch remains a separate Git review.

To send one proposal immediately, an operator can run `python scripts/publish-change.py "$WORKSPACE_ID" "$PROPOSAL_ID"`.

### Open GitHub pull requests

With a GitHub App, the sender also opens a pull request for each new branch and shows its status in the proposal: open, merged or closed, checks, reviews, conflicts, and commits added after the approval in TracePilot.

1. [Register a GitHub App](https://docs.github.com/en/apps/creating-github-apps/registering-a-github-app/registering-a-github-app) without a webhook and with these repository permissions: **Pull requests** read and write, **Checks** read, **Commit statuses** read. Install it only on the repositories you connect.
2. Set `TRACEPILOT_GITHUB_REPOSITORIES` in both the web and the sender, for example `{"559e06c6-f8b8-449a-b510-1d44f720d278": {"repository": "team/sales", "base": "main"}}`. Use the repository that `TRACEPILOT_GIT_DESTINATIONS` pushes to. `base` defaults to `main`. The web uses the setting only to tell reviewers what approval does.
3. Set `TRACEPILOT_GITHUB_APP_ID` and `TRACEPILOT_GITHUB_APP_KEY_FILE` (path of the private key) in the sender only. The sender does not start if they are missing or the key cannot be read. For GitHub Enterprise Server also set `TRACEPILOT_GITHUB_API`, such as `https://github.example.com/api/v3`. The sender needs access to that address, or `api.github.com`, over HTTPS.

The pull request contains the title and description of the proposal and its ID, but no names of the author or reviewer. `@name` and `Fixes #1` in a description work as usual on GitHub, so reviewers should read it as well.

**Opening a pull request can start workflows with access to repository secrets**, because the branch is in the same repository. Before you turn this on, check the `pull_request` and `push` workflows and protect deployment secrets with environments that need approval. Protect the base branch so that merging needs a review on GitHub. TracePilot never merges.

The sender asks for the status every minute after a change and less often later, at most once a day. **Refresh status** asks within seconds. Attempts continue while GitHub is unreachable, and rate limits are respected. If GitHub refuses a pull request, the proposal says so and a reviewer can try again. Branches created before the repository was connected do not get pull requests.

## Compare analysis quality

**Admin console → Analysis quality** compares two settings on questions with known answers. The model, reasoning effort, runtime profile, project instructions and an approved skill can differ.

- Add the 30 built-in samples or write your own. The built-in ones use invented data for calculations, joins, dates, units and spreadsheets. They cannot replace questions from your organization, so also collect 30 or more cases that people reported. Enter one expected value per line, with a tolerance such as `±1%` if needed. Grading only checks that each number or text appears in the answer. Read the answers to judge the reasoning.
- Choose 1–5 **rounds**. Three rounds of 30 samples are 180 runs, and up to 300 can start at once. The result page of a finished comparison can repeat it and add the outcomes, up to 10 rounds in total.
- The result compares the share of correct answers for each sample and shows how likely such a difference is by chance if both settings are equally good. Only below 5% is it called clear. A sample counts once however often it runs, so add samples rather than rounds to find small differences. Repeating until the result looks right mistakes chance for a difference, so choose the number of rounds beforehand.
- Reported cases are questions that the setting used then got wrong, which puts that setting at a disadvantage. Check that the other samples, shown separately, agree.
- Comparisons use the normal queue, one run at a time for each side, and cost tokens. The result page can stop the remaining runs. Stopped runs are not graded, and failed runs count as wrong. Delete the two workspaces created in the administrator's name when you no longer need them. Results remain after the chats expire.
- People can mark each answer as helpful or report a problem. Administrators see the share by model. A request and answer appear only if their author shares them, and can become a sample.
- **Send and choose files to share** adds files to a report. Administrators see only the files that the author selects, as they were when the analysis started: up to 30 files and 1 MiB in total, as CSV, Excel, text or document files. The access history records that files were shared.
- The copies in a report are deleted when the author stops sharing, an administrator closes it or makes it a sample, or the chat is deleted. The copy in a sample is deleted once the sample and every comparison that used it are deleted. Comparison workspaces contain the files too, so delete them as well.
- Only administrators can use samples made from reports. They do not appear in other people's skill trials.

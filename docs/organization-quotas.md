# Organization quotas

English | [한국어](organization-quotas.ko.md)

Operators can share monthly and concurrent run limits across accounts in several workspaces. The default configuration has no organizations. Membership affects runtime limits and resource selection. Workspace access and directory visibility remain under their existing policies.

## Configure a snapshot

Use the current web environment with its Python dependencies and migration 051 applied. Keep the UTF-8 JSON file in a restricted location outside the public checkout. For example, an internal directory export can generate this file using the exact case-sensitive account IDs returned by the identity provider.

```json
{
  "organizations": [
    {
      "id": "finance",
      "members": ["alice", "bob"],
      "monthly_runs": 1200,
      "monthly_tokens": 10000000,
      "max_running": 5,
      "monthly_zone": "Asia/Seoul",
      "allowed": {
        "models": ["@default", "small"],
        "servers": ["docs"],
        "agents": [],
        "packages": [],
        "profiles": ["@legacy", "approved"]
      }
    }
  ]
}
```

Each organization needs a unique ID, at least one member and at least one numeric limit or resource policy. IDs use the service identity format and may contain up to 512 UTF-8 bytes. Each account can belong to one organization. The validator checks structure and ID syntax. Confirm account IDs against your directory before applying. Omit a limit or use `null` for unlimited. Zero pauses new work for that organization.

## Validate and apply

Validation runs offline without querying the database.

```sh
python scripts/sync-organizations.py /etc/tracepilot/organizations.json
```

**Applying replaces all organization policies and memberships.** Accounts omitted from the new file lose their previous organization limits. Retain the previous snapshot for rollback. With `DATABASE_URL` pointing to the intended installation, run the following from the checkout.

```sh
python scripts/sync-organizations.py /etc/tracepilot/organizations.json --apply
```

The importer replaces the snapshot in one transaction serialized with job admission and admin quota changes. No service restart is needed. Reapply the previous snapshot to roll back. To disable all organization quotas, apply `{"organizations":[]}`.

## Accounting and queue behavior

- Personal and workspace restrictions take precedence. Organization limits apply to manual and scheduled runs when the controller claims a job. Already running work continues. Blocked requests stay queued while their chats remain eligible.
- Current members contribute their full configured calendar month of usage across all workspaces, including activity before joining. Moving a member moves that member's current-month usage to the new group. Changing the snapshot does not rewrite usage records.
- Running jobs reserve one run. Runs are attributed to their start date, including failed or canceled work that started. Model calls count known input and output tokens on their own start date. Cached input is included once. Missing provider measurements can undercount usage. A token threshold gates subsequent starts and in-flight work can exceed it.
- An organization can regain capacity when a concurrent run ends, the configured month rolls over or an operator raises a limit. The queue indicates an organization limit without displaying other members' identities.


## Resource policy and time zone

Use IDs from your installation in place of the example values. A missing category allows all otherwise available entries. An empty list denies the entire category. Lists restrict connection IDs, not user-facing labels. They cover both private and shared connections. `servers` means MCP, `agents` means A2A, and `packages` means Pi packages. `@default` is the environment model and `@legacy` is the runtime without a profile. When a shared default model or project default profile is configured, list its actual ID. These settings constrain platform resource selection. Keep the sandbox and network policy in force for user code.

The database checks the resolved settings of each new run, including scheduled runs. Applying a new policy closes disallowed queued runs as failed. Already running work continues. Validate in staging first. Removing a restriction does not restart canceled or failed work.

`monthly_zone` defaults to UTC. Use an IANA time zone available in Python and PostgreSQL. This affects organization admission only. Reports and personal and workspace quotas stay in UTC. The service corrects UTC day totals using minute aggregates at month boundaries. Migration 051 reconstructs these from available records of the last 35 days. Pre-upgrade activity from previously deleted chats lacks precise timestamps and retains UTC attribution.

## Directory synchronization

A trusted site adapter can supply the entire policy snapshot. Mount a private module on the Python path, returning the same dictionary as the JSON example. Use stable account IDs from your identity provider. The interactive user directory is requester-scoped and cannot enumerate the entire organization by default.

```python
class PolicyFeed:
    def snapshot(self):
        return {"organizations": directory.export_complete_runtime_policies()}
```

Provide your own directory client and reject partial results in the adapter. Validate first, then schedule the second command with a Kubernetes CronJob using `concurrencyPolicy: Forbid`. Supply DB credentials only to the job that applies the snapshot.

```sh
python scripts/sync-organizations.py --provider company.policies:PolicyFeed
python scripts/sync-organizations.py --provider company.policies:PolicyFeed --apply
```

Failures preserve the previous snapshot. An empty provider result requires `--accept-empty`. A nonempty partial snapshot would remove policies for absent members. Keep a backup and alert on sync failures.

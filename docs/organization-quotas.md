# Organization quotas

English | [한국어](organization-quotas.ko.md)

Operators can share monthly and concurrent run limits across accounts in several workspaces. The default configuration has no organizations. Membership affects runtime admission only. Workspace access and directory visibility remain under their existing policies.

## Configure a snapshot

Use the current web environment with its Python dependencies and migration 044 applied. Keep the UTF-8 JSON file in a restricted location outside the public checkout. For example, an internal directory export can generate this file using the exact case-sensitive account IDs returned by the identity provider.

```json
{
  "organizations": [
    {
      "id": "finance",
      "members": ["alice", "bob"],
      "monthly_runs": 1200,
      "monthly_tokens": 10000000,
      "max_running": 5
    }
  ]
}
```

Each organization needs a unique ID, at least one member and at least one numeric limit. IDs use the service identity format and may contain up to 512 UTF-8 bytes. Each account can belong to one organization. The validator checks structure and ID syntax. Confirm account IDs against your directory before applying. Omit a limit or use `null` for unlimited. Zero pauses new work for that organization.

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
- Current members contribute their full UTC calendar month of usage across all workspaces, including activity before joining. Moving a member moves that member's current-month usage to the new group. Changing the snapshot does not rewrite usage records.
- Running jobs reserve one run. Runs are attributed to their start date, including failed or canceled work that started. Model calls count known input and output tokens on their own start date. Cached input is included once. Missing provider measurements can undercount usage. A token threshold gates subsequent starts and in-flight work can exceed it.
- An organization can regain capacity when a concurrent run ends, the UTC month rolls over or an operator raises a limit. The queue indicates an organization limit without displaying other members' identities.

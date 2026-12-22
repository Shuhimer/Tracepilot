# Account lifecycle

English | [한국어](account-lifecycle.ko.md)

## Connect an account authority

An administrator's directory search can hide active coworkers. TracePilot never infers termination from that search, an empty membership snapshot or an inactive workspace. Enable this feature only with a trusted, independent source of account status.

Apply all migrations through the release, including 053–055. Package your private Python factory in the web image and set `TRACEPILOT_ACCOUNT_STATUS_PROVIDER=company_accounts:create` consistently for the web replicas, controller and both notification and webhook senders. The standard controller manifest reads the optional key from `analysis-config`. Mount the private package and its own read-only credentials in each process that uses it. Allow only the network access the provider needs. Workers need no account credentials.

The factory takes no arguments and returns an object with a synchronous `status(user_id)` method. For example, a site package can wrap a short-lived, local HR snapshot.

```python
from company_hr import read_fresh_snapshot

class Accounts:
    def status(self, user_id):
        snapshot = read_fresh_snapshot()
        if snapshot is None:
            return "UNKNOWN"
        return snapshot.get(user_id, "UNKNOWN")

def create():
    return Accounts()
```

Use stable IDs matching [site integration](site-integration.md). Return exactly `ACTIVE`, `DISABLED` or `UNKNOWN`. Reserve `DISABLED` for a confirmed deactivation or authoritative removal. A partial snapshot, unexpected absence or provider failure must produce `UNKNOWN`. Enforce short I/O deadlines inside your provider. Factory instances are reused per process, so refresh the underlying data and keep the client thread-safe. Configure the administrator accounts before rolling out.

With no provider configured, existing authentication, token directory checks and automation continue. The console disables account cleanup. When configured, status is checked for interactive requests and token use, at schedule submission, before admission, on running job reconciliation and before sending external notifications. Unknown states block protected web requests with 503. Queued requests wait and due occurrences retain their original time. Deferrals do not consume notification attempts, but normal outbox age limits apply. Controller reconciliation withholds job creation and result commitment until the status is known. Existing Kubernetes jobs keep their deadlines.

The controller looks up several accounts at once, outside database locks, and waits at most 10 seconds in each cycle. Accounts without an answer count as `UNKNOWN` until the next cycle. Only `ACTIVE` results are reused, for 15 seconds, so a deactivation can reach run admission up to 15 seconds late.

The optional provider method `last_active_at(user_id)` returns a timezone-aware Python datetime or `None`. The controller stores the latest observation for the **Inactive account days** filter. Missing or unavailable timestamps remain unknown. Inactivity alone never suspends an account.

## Review and transfer

In **Admin console → Account lifecycle**, search an account ID or review owners of workspaces inactive for 30, 90 or 180 days. This filter uses workspace activity, not sign-in history. The disabled filter uses the last recorded check. Rows and mutations check the provider again. The controller reviews one eligible account each cycle, normally revisiting it after at least an hour. Cleanup timing depends on account count. Access checks never depend on a previous positive result.

- A confirmed disabled account loses access. The controller pauses schedules, requests cancellation of running work, cancels queued work, revokes personal tokens and clears outbound subscriptions. The administrator can run this cleanup immediately. Paused schedules require explicit reactivation and revoked credentials must be replaced.
- Select up to 100 memberships to remove in one operation. Removal revokes shared chats, workflow templates, schedules and pending work for those workspaces. The access log records removed memberships.
- To transfer a project, choose a verified active project administrator or member and confirm the workspace name. The former owner receives no grant. The project's files stay in place. Personal default storage cannot be transferred. If no active successor is available, review access before taking any irreversible action.
- Review publications before removing membership or transferring ownership. Unpublish individually to remove a report and its versions. A legacy report with no workspace link appears for review only. Existing reader access is governed by publisher membership. Personal chats, tokens and schedules never transfer to the new owner.
- Delete only after confirming the current owner and exact name. A busy workspace cannot be deleted. If object cleanup fails, retry from **Manage all storage**.

Before production rollout, exercise a directory outage, restoration, deactivation with a queued job, a staged ownership transfer and activation of a replacement account. The isolated test is `python scripts/run-tests.py account_lifecycle` with a test `DATABASE_SERVER`.

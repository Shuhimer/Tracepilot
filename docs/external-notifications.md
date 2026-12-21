# External notifications

English | [한국어](external-notifications.ko.md)

Delivery is optional. The in-app inbox works without a sender. After the operator enables channels, open **Notifications → External notifications**, check events for each channel and save. Unchecking an event removes undelivered items for that subscription. Existing inbox items are never replayed.

| Event | When it is queued |
|---|---|
| Scheduled run failed | The run fails with no scheduled retry left. Manual failures stay in the inbox. |
| Needs my answer | An interactive dialog opens or a completed analysis asks a follow-up question. Answering before dispatch suppresses delivery. |
| Analysis finished after 10 minutes or more | A successful run lasted at least ten minutes from admission to completion and does not request an answer. Queue time is excluded. |

Messages contain the status and a link requiring normal login. No prompt, answer, title, file content or failure detail is copied. Users cannot choose an arbitrary destination.

## Deploy

1. Apply migration 048. Set `TRACEPILOT_NOTIFICATION_CHANNELS=email,messenger` on the web deployment and sender. To enable one channel, specify only its name. The default is empty.
2. Run a separate supervised process using the application code and `python -m service.notification_sender`. Give it `DATABASE_URL`, the public HTTPS `PUBLIC_ORIGIN` without a path and the channel settings below. Keep delivery secrets in the sender only. Allow egress to PostgreSQL and the selected internal transports.
3. Check account mappings before enabling subscriptions. Restart the sender after changing mappings or credentials. To turn delivery off, stop the sender and remove the channels from the web deployment. Existing subscriptions persist. To remove a retired channel permanently, delete its subscriptions, for example `DELETE FROM notification_subscription WHERE channel='email';`. This also deletes its queued deliveries.

### Email

| Sender setting | Value |
|---|---|
| `TRACEPILOT_SMTP_HOST`, `TRACEPILOT_SMTP_PORT` | SMTP relay hostname and port (default 587). STARTTLS with certificate verification is mandatory. Include the internal CA in the system trust store. |
| `TRACEPILOT_SMTP_FROM` | A single bare sender address |
| `TRACEPILOT_SMTP_USER`, `TRACEPILOT_SMTP_PASSWORD` | Optional paired credentials |
| `TRACEPILOT_SMTP_RECIPIENTS` | Trusted account mapping such as `{"alice":"alice@example.org"}`. Unmapped accounts cannot receive mail. |

### Company messenger

Set `TRACEPILOT_MESSENGER_PROVIDER=company.alerts:create` in the sender. Install the private module in the sender image or mount it on its Python path. A factory returns an object with this contract.

```python
class Messenger:
    def send(self, *, owner_id, event_id, event, url):
        # Resolve a private destination in your trusted directory.
        recipient = directory.resolve(owner_id)
        return client.send_direct(recipient, text=f"{event} {url}", idempotency_key=event_id)

def create():
    return Messenger()
```

Supply the site-specific directory and client in that module. Event values are `failed`, `question` and `completed`. Return False or raise on failure. Use bounded network timeouts and deduplicate by event ID.

## Delivery guarantees

The database queues one item per notice and subscribed channel in the same transaction as the notice. Before sending, the dispatcher rechecks access, expiry, pending questions and the subscription. Changes cannot recall an in-flight transport request. Workers claim a two-minute lease and retry with exponential delay for up to eight attempts. The running sender discards events older than 24 hours and logs exhausted event IDs without error text. A crash after delivery can produce duplicates. SMTP uses a stable Message-ID, which does not guarantee deduplication.

Run `python scripts/run-tests.py external_notifications notifications` with an isolated test PostgreSQL server configured in `DATABASE_SERVER`. These tests use simulated transports. Verify relay delivery and your private adapter with a test account before wider rollout.

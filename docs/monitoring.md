# Monitoring TracePilot

English | [한국어](monitoring.ko.md)

## Diagnose a delay

Apply migration 046 before updating the web service and [webhook sender](integration-api.md). Open **Admin console → Operations** and select **Refresh** for a fresh snapshot.

- Check queue reasons before adding workers. A user, workspace or organization quota can hold requests while slots are free.
- Review the 24-hour P95 by stage. Missing timestamps do not enter the percentile. The failure ratio uses completed successes and failures and excludes cancellations and inherited runs.
- **Latest connection tests** records the last completed test since migration for each type across accounts, including personal tests. A saved configuration can outlive its test. Confirm the relevant connection directly before diagnosing an outage. No URLs, credentials, account IDs or test payloads appear in the panel.
- Storage includes logical bytes in current files across workspaces. Retained versions and bucket capacity are outside this measurement. The maximum ratio compares each positive workspace or owner limit with its own usage. Exceeded counts also include zero limits with existing files.

## Investigate webhooks

The sender updates its heartbeat when polling its enrolled destination, including idle periods. A missing heartbeat for 60 seconds marks the sender stale. Check the sender process, destination enrollment and database connectivity. A recent heartbeat with an old backlog points to a slow or failing receiver. Review sender logs and receiver status. Avoid rotating the destination as a retry mechanism because rotation clears pending events.

Site-wide counters survive sender restarts and destination changes. A failed attempt can still lead to delivery. Eight attempts exhaust the event. Expiry counts events discarded after 24 hours when the sender polls. Replacements count occupied slots overwritten in the 10,000-slot queue even when the sender is offline. Intentional removal after revocation, deletion, disablement or rotation is excluded. Reconcile lost events with source records. The counters measure committed sender outcomes and cannot guarantee exactly-once receipt.

## Collect private metrics

1. Set a separate random `TRACEPILOT_METRICS_TOKEN` of at least 32 printable, non-space ASCII characters on the web deployment and restart it. Distribute the same value to Prometheus as a mounted Secret. Never include it in worker configuration, URLs or repository files.
2. Keep `/internal/metrics` off the public ingress. Use a trusted internal TLS gateway or service mesh with access restricted to the scraper. The following example assumes an internal TLS gateway forwarding the path to the web service. Replace the hostname with its certificate name.
3. Mount [the example rules](tracepilot.rules.yml), adjust thresholds and configure Alertmanager receivers. Merge these entries with existing Prometheus settings.

```yaml
rule_files:
  - /etc/prometheus/tracepilot.rules.yml
scrape_configs:
  - job_name: tracepilot
    scrape_interval: 60s
    scheme: https
    metrics_path: /internal/metrics
    authorization:
      type: Bearer
      credentials_file: /etc/prometheus/secrets/tracepilot-token
    tls_config:
      ca_file: /etc/prometheus/secrets/internal-ca.crt
    static_configs:
      - targets: ["tracepilot-metrics.internal:443"]
```

Use a single target per installation because all web replicas report the same database totals. A missing or invalid server token disables the endpoint (404). Wrong credentials return 403. Run `promtool check rules /etc/prometheus/tracepilot.rules.yml` and verify `up{job="tracepilot"}` and `tracepilot_queue_length` after reloading. The endpoint reports aggregate values without per-user labels. Ratios and timing series are absent when samples are unavailable. Scraping scans workspace sizes and computes queue policies, so measure query costs before increasing frequency.

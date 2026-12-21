# Checks and upgrade rehearsal

English | [한국어](verification.ko.md)

## Select a check

- [TracePilot Checks](../.github/workflows/checks.yml) runs on pushes and pull requests to `main`. Use **TracePilot checks** as the required status. Fast tests and the PostgreSQL suites use local application fixtures. CI still needs access to dependency sources for setup. The Connections job binds a private test address on the runner's loopback device. Chromium and the pinned Pi CLI run together for connection draft review.
- [Extended TracePilot checks](../.github/workflows/extended.yml) runs daily at 02:27 UTC or from **Actions → Run workflow**. The 1 GiB upload, rejection and output checksum check needs at least 6 GiB of temporary space. To include public Context7, Immersive Commons, PyPI and npm checks, enable **public_checks** for one manual run or set the Actions repository variable `TRACEPILOT_PUBLIC_CHECKS=true` for scheduled runs. Leave these options off in restricted environments. Public service availability and data can change independently of this repository.
- Add each new test script to one suite. Run `python scripts/check-ci.py` after installing `requirements-dev.txt` to catch missing, duplicated or unknown entries.

For a local run, follow the [test prerequisites](../AGENTS.md). Set `DATABASE_SERVER` to a dedicated PostgreSQL test server DSN with database creation permission. The runner creates, migrates and drops a fresh database for each test. Use an isolated environment without deployment secrets or storage settings. For `personal_http`, set `TEST_PRIVATE_IP` to a locally assigned RFC1918 address and exclude that address from proxying.

```sh
python scripts/run-tests.py roadmap_upgrade recovery cancel_run
python scripts/run-tests.py registry_integration runtime_pip
```

To deliberately contact the public test services, run `python scripts/run-tests.py --allow-public public_mcp public_a2a live_registries`. For internal mirrors use the explicit endpoint options in the [installation guide](install-minio.md).

## Automated rollback check with generated data

Set `DATABASE_SERVER` to an isolated PostgreSQL test server. The test role needs `CREATEDB` and enough space for three small databases. Run from the repository root.

```sh
python scripts/rehearse-upgrade.py
```

This command accepts no source database or real storage paths. It creates a fresh 036 installation with a sample run, model usage, a viewer and one local file. PostgreSQL copies the idle fixture with `CREATE DATABASE ... TEMPLATE` and the script snapshots its temporary files separately. The original fixture then migrates through the latest numbered SQL file in one transaction. The release migration command runs again to check the ledger. The script verifies the backfill and tests rollback to another freshly created database and file tree. Both checks verify the saved run, read grant, file size and SHA-256 checksum. The script removes its three databases and temporary files on exit.

The JSON summary reports snapshot time, individual SQL durations, total upgrade time through commit, and restore time including verification. An independent connection samples relation locks and blocking processes about every 10 ms while migrations run. A blocked sample means the upgrading connection was waiting for another process. Short waits can go unobserved. Zero blockers on an idle test schema says nothing about the wait experienced by live users. These same-cluster copies exercise rollback logic only. Use the archive and storage rehearsal below to measure the real maintenance window.

## Rehearse the release

1. Record deployed image digests, config, secret references, schema version and PostgreSQL version. Stop new submissions and scheduling, drain active work, then quiesce application writers and senders. Take a consistent database and storage backup. Record the bucket snapshot or PVC snapshot ID. Preserve the encryption keys separately.
2. Restore to **an isolated writable staging copy** with separate storage and no outbound delivery to real recipients. Use a fresh empty database, matching PostgreSQL tools and local credential files. The following example expects connection service names configured in libpq. Keep the archive in protected storage.
3. Run the release migration on the copy. The CI fixture prints per-file times for a populated 035 schema, seeds a schedule at 044, migrates through the latest schema and checks accounting and deletion. The copy measures actual backfill and lock effects. The migration transaction holds locks until commit.

```sh
umask 077
pg_dump -Fc -d service=backup_source -f tracepilot.dump
pg_restore --exit-on-error --no-owner --no-acl -d service=empty_rehearsal tracepilot.dump
export DATABASE_URL='service=empty_rehearsal application_name=tracepilot_rehearsal'
time python -m service.migrate
python -m service.migrate
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -c 'SELECT name FROM schema_migrations ORDER BY name DESC LIMIT 1'
```

From a second staging connection, sample lock waits during migration. Compare elapsed time with the maintenance window. A populated `usage_totals` table feeds the `usage_daily` view.

```sql
SELECT pid, clock_timestamp() - xact_start AS elapsed, wait_event_type, wait_event,
       pg_blocking_pids(pid) AS blockers
FROM pg_stat_activity
WHERE application_name = 'tracepilot_rehearsal' AND state = 'active';
```

4. Verify permissions, a sample file checksum, daily usage totals, a scheduled report refresh and restart recovery against the copy. Reconcile any pending deliveries before enabling senders. Test the [installer verification](install-minio.md) with dedicated credentials.
5. On failure keep writers stopped. Restore the matched database, storage, secrets and previous image set to a clean environment. Check access, file integrity and in-flight jobs before switching traffic. Database restore alone can leave file references inconsistent. Record actual restore time and the last recoverable write.

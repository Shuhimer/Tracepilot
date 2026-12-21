# PostgreSQL schema

English | [한국어](README.ko.md)

The web Deployment's initContainer calls the repository's [migration runner](../service/migrate.py). It applies numbered SQL files in this directory in name order and records applied filenames in `schema_migrations`. Add a SQL file with the next number when changing the schema.

Set `DATABASE_URL` to a dedicated empty test database and install the web dependencies, then run from the repository root:

```sh
python -m service.migrate
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f db/tests/session.sql
```

The [queue checks](tests/session.sql) cover duplicate request keys, concurrent execution limits in the same workspace, permissions and expiration, and roll back the test transaction. See the [installation guide](../docs/install-minio.md) for production installation and upgrades.

Runtime resource profiles and workspace grants are introduced by migration 030. Each new analysis snapshots the applicable profile so queued jobs retain their original resource limits even if an administrator changes or deletes the profile. A restricted default unavailable to a workspace falls back to the legacy runtime limits.

Migration 032 stores the latest runtime metrics and collection status. Apply both 030 and 032 before starting the new controller, even when Metrics Server integration is disabled.

Apply migrations 038–059 in order before starting the updated controller. They add usage accounting, schedules, access history retention, storage quotas, notifications, optional webhooks and organization limits. Daily totals remain after a source chat expires. See the [upgrade guide](../docs/install-minio.md) for deployment steps.

To verify an upgrade from a populated 035 schema through 044 to the latest version, set `DATABASE_SERVER` to an isolated PostgreSQL test server with permission to create databases. Run `python scripts/run-tests.py roadmap_upgrade`. The runner creates a disposable database per test and removes it on exit.

Migrations 045–052 add personal access tokens, delivery monitoring, independent workflows, external notification subscriptions, history indexes, project preferences, organization resource policy and cost estimates. Back up before upgrading and measure index creation and quota backfill on a restored copy. See [verification](../docs/verification.md).

Migrations 053–059 add account status, scoped actions, schedule templates, execution modes, worker input metrics, project teams and change review. Update all images together.

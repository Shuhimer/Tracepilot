# PostgreSQL schema

English | [한국어](README.ko.md)

The web Deployment's initContainer calls the repository's [migration runner](../service/migrate.py). It applies numbered SQL files in this directory in name order and records applied filenames in `schema_migrations`. Add a SQL file with the next number when changing the schema.

Set `DATABASE_URL` to a dedicated empty test database and install the web dependencies, then run from the repository root:

```sh
python -m service.migrate
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f db/tests/session.sql
```

The [queue checks](tests/session.sql) cover duplicate request keys, concurrent execution limits in the same workspace, permissions and expiration, and roll back the test transaction. See the [installation guide](../docs/install-minio.md) for production installation and upgrades.

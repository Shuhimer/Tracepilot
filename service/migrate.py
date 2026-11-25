import os
from pathlib import Path
import psycopg

with psycopg.connect(os.environ["DATABASE_URL"]) as connection:
    connection.execute("SELECT pg_advisory_xact_lock(51983418)")
    connection.execute("CREATE TABLE IF NOT EXISTS schema_migrations (name text PRIMARY KEY)")
    for path in sorted(Path("db").glob("[0-9]*.sql")):
        if connection.execute("SELECT 1 FROM schema_migrations WHERE name=%s",(path.name,)).fetchone():
            continue
        sql = path.read_text().strip().removeprefix("BEGIN;").removesuffix("COMMIT;")
        connection.execute(sql)
        connection.execute("INSERT INTO schema_migrations VALUES (%s)",(path.name,))

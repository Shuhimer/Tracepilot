"""Run integration tests in fresh PostgreSQL databases.

Set DATABASE_SERVER to a PostgreSQL test DSN with CREATEDB permission, then run
python scripts/run-tests.py workspace_access project_roles
"""
import argparse
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo


ROOT = Path(__file__).resolve().parents[1]


def run_test(server, test):
    database = "tracepilot_test_" + uuid4().hex
    identifier = sql.Identifier(database)
    print(f"Running {test}", flush=True)
    with psycopg.connect(server, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(identifier))
        try:
            with TemporaryDirectory(prefix="tracepilot-test-") as temp:
                env = dict(os.environ, DATABASE_URL=make_conninfo(server, dbname=database),
                           PYTHONPATH=str(ROOT), BLOB_ROOT=str(Path(temp) / "blobs"), TMPDIR=temp)
                # Keep local test writes out of any bucket configured in the caller's shell.
                env.pop("S3_BUCKET", None)
                for arguments in (["-m", "service.migrate"], [f"tests/{test}.py"]):
                    subprocess.run([sys.executable, *arguments], check=True, cwd=ROOT, env=env)
        finally:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(identifier))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tests", nargs="+", choices=sorted(p.stem for p in (ROOT / "tests").glob("*.py")))
    args = parser.parse_args()
    server = os.getenv("DATABASE_SERVER")
    if not server:
        parser.error("DATABASE_SERVER must point to an isolated test server")
    for test in args.tests:
        run_test(server, test)


if __name__ == "__main__":
    main()

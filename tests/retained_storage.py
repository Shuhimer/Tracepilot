"""Admin storage accounting against a dedicated, migrated PostgreSQL database."""
from uuid import uuid4

from branches import run, session
from cancel_run import auth
from smoke import app, db


def main():
    client = app.test_client()
    name = f"Versions {uuid4()}"
    admin = {**auth("operator"), "Accept-Language": "en"}
    with db() as c:
        storage = c.execute("INSERT INTO personal_storage(owner_id,name) VALUES ('alice',%s) RETURNING id",
                            (name,)).fetchone()["id"]
        other = c.execute("INSERT INTO personal_storage(owner_id) VALUES ('bob') RETURNING id").fetchone()["id"]
    sid = session(storage)
    first = run(storage, sid, "First", "succeeded")
    second = run(storage, sid, "Second", "succeeded")
    old, current = uuid4(), uuid4()
    with db() as c:
        c.execute("""INSERT INTO workspace_file(storage_id,path,blob,size_bytes)
                     VALUES (%s,'renamed',%s,10), (%s,'other',%s,7)""", (storage, current, other, old))
        c.execute("""INSERT INTO run_input_file(run_id,path,blob,size_bytes)
                     VALUES (%s,'original',%s,10), (%s,'old',%s,7), (%s,'old',%s,7), (%s,'deleted',%s,7)""",
                  (first, current, first, old, second, old, second, uuid4()))
        c.execute("""INSERT INTO run_input_file(run_id,path,legacy_id,size_bytes)
                     VALUES (%s,'legacy',%s,40)""", (first, uuid4()))

    def check(count, size):
        response = client.get("/admin/storage", headers=admin, query_string={"q": name})
        assert response.status_code == 200
        page = response.get_data(as_text=True)
        assert 'data-label="Files">1</td>' in page
        assert 'data-label="File size">10 Bytes</td>' in page
        assert f'data-label="Retained versions">{count}</td>' in page
        assert f'data-label="Retained size">{size} Bytes</td>' in page

    check(2, 14)
    for rid, remaining in [(second, 1), (first, 0)]:
        with db() as c:
            c.execute("DELETE FROM analysis_run WHERE id=%s", (rid,))
        check(remaining, remaining * 7)
    print("Admin storage counts distinct historical inputs until their last run is removed.")


if __name__ == "__main__":
    main()

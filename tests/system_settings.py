"""Exercise the administrator form and concurrent edits on a dedicated migrated DB."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from cancel_run import auth
from smoke import app, db
from service.system_settings import current_settings
from service import catalog


def main():
    client = app.test_client()
    url = "/admin/system"
    admin = auth("operator")
    form = {"revision": "0", "max_runtimes": "3", "analysis_timeout_seconds": "180", "probe_timeout_seconds": "30"}
    with patch.dict("os.environ", {"MAX_JOBS": "17"}), db() as c:
        assert current_settings(c)["max_runtimes"] == 17
    assert client.get(url).status_code == 401
    for user in ("alice", "bob"):
        assert client.get(url, headers=auth(user)).status_code == 403
        assert client.post(url, data=form, headers=auth(user)).status_code == 403
    assert client.post(url, data=form, headers={**admin, "Origin": "https://other.test"}).status_code == 403
    for key, value in (("max_runtimes", "-1"), ("analysis_timeout_seconds", "86401"),
                       ("probe_timeout_seconds", "1.5"), ("revision", "-1")):
        assert client.post(url, data={**form, key: value}, headers=admin).status_code == 400
    with db() as c:
        assert current_settings(c)["revision"] == 0

    barrier = Barrier(2)
    def update(cap):
        with app.test_client() as writer:
            barrier.wait(timeout=5)
            response = writer.post(url, data={**form, "max_runtimes": cap}, headers=admin)
            return response.status_code, cap
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = dict(pool.map(update, ("3", "4")))
    assert set(results) == {303, 409}, results
    with patch.dict("os.environ", {"MAX_JOBS": "99"}), db() as c:
        assert current_settings(c) == {"revision": 1, "max_runtimes": int(results[303]),
                                       "analysis_timeout_seconds": 180, "probe_timeout_seconds": 30}
    with db() as c:
        storage=c.execute("INSERT INTO personal_storage(owner_id,name) VALUES ('alice','Diagnostics fixture') RETURNING id").fetchone()["id"]
        sid=c.execute("INSERT INTO analysis_session(owner_id,storage_id) VALUES ('alice',%s) RETURNING id",(storage,)).fetchone()["id"]
        c.execute("""INSERT INTO analysis_run(storage_id,session_id,request_key,prompt,status,created_at,started_at,
                     worker_started_at,execution_started_at,first_text_at,finalizing_at,finished_at)
                     VALUES (%s,%s,%s,'completed','succeeded',now()-interval '20s',now()-interval '18s',
                     now()-interval '16s',now()-interval '14s',now()-interval '10s',now()-interval '2s',now())""",
                  (storage,sid,uuid4()))
        rid=c.execute("""INSERT INTO analysis_run(storage_id,session_id,request_key,prompt,status,startup_reason)
                     VALUES (%s,%s,%s,'private prompt','running','image_pull_error') RETURNING id""",
                  (storage,sid,uuid4())).fetchone()["id"]
    diagnostics=client.get(url,headers=admin)
    assert diagnostics.status_code==200
    assert f"run-{rid}".encode() in diagnostics.data and b"Image pull failed" in diagnostics.data
    assert b"Successful runs measured in the past 24 hours: 1." in diagnostics.data and b"10.0</dd>" in diagnostics.data
    assert b"private prompt" not in diagnostics.data
    with patch.dict("os.environ", {"MODEL_ID":"deployment", "MODEL_URL":"https://example.org/model",
                                   "MODEL_KEY":"fixture", "MODEL_IMAGE_INPUT":"true"}):
        settings = {**form, "revision": "1", "image_input_mode": "off", "metrics_mode": "on"}
        assert client.post(url, headers=admin, data={**settings, "metrics_mode":"invalid"}).status_code == 400
        assert client.post(url, headers=admin, data=settings).status_code == 303
        with db() as c:
            assert not catalog.worker_settings({}, c)["image_input"]
            registered = {"id":"registered", "url":"https://example.org", "image_input":True}
            assert catalog.worker_settings({"model":"a","connections":{"a":registered}}, c)["image_input"]
        reset = {**settings, "revision":"2", "image_input_mode":"default", "metrics_mode":"default"}
        assert client.post(url, headers=admin, data=reset).status_code == 303
        with db() as c:
            assert catalog.worker_settings({}, c)["image_input"]
            assert current_settings(c, with_modes=True)["metrics_mode"] is None
    print("Admin authorization, deployment defaults, range validation, concurrent updates and persistence passed.")


if __name__ == "__main__":
    main()

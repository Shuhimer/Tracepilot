"""Exercise the administrator form and concurrent edits on a dedicated migrated DB."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

from cancel_run import auth
from smoke import app, db
from service.system_settings import current_settings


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
    print("Admin authorization, deployment defaults, range validation, concurrent updates and persistence passed.")


if __name__ == "__main__":
    main()

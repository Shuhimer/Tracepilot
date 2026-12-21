"""Version preview and restoration are owner-only and keep the published URL."""
from uuid import uuid4
from smoke import app, db


def main():
    with db() as c:
        sid=c.execute("INSERT INTO personal_storage(owner_id) VALUES ('alice') RETURNING id").fetchone()["id"]
        pid=c.execute("""INSERT INTO publication(owner_id,storage_id,source_session,readers,report)
            VALUES ('alice',%s,%s,'{bob}','{"title":"Latest"}') RETURNING id""",(sid,uuid4())).fetchone()["id"]
        vid=c.execute("""INSERT INTO published_version(publication_id,report)
            VALUES (%s,'{"title":"Earlier"}') RETURNING id""",(pid,)).fetchone()["id"]
    path=f"/p/{pid}"
    preview=path+"?version="+str(vid)
    restore=f"{path}/restore/{vid}"
    owner,reader=("alice","pw"),("bob","pw")
    client=app.test_client()
    headers={"Origin":"https://test"}
    assert client.get(preview,auth=reader).status_code==404
    assert "Earlier" in client.get(preview,auth=owner).text
    assert "Earlier" not in client.get(path,auth=reader).text
    assert client.post(restore,auth=reader,headers=headers).status_code==404
    assert client.post(restore,auth=owner,headers=headers).location==path
    assert "Earlier" in client.get(path,auth=reader).text
    with db() as c:
        assert c.execute("SELECT count(*) n FROM published_version").fetchone()["n"]==2
        assert c.execute("SELECT action FROM workspace_audit").fetchone()["action"]=="report_restored"
    print("Owner preview, restoration, audit trail and stable URL passed.")


if __name__=="__main__":
    main()

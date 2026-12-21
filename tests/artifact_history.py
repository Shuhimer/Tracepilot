"""Compare a protected text history and save a non-overwriting copy."""
from io import BytesIO
from uuid import uuid4
from cancel_run import auth
from smoke import app, db
from service import blobs


def main():
    app.testing = True
    alice, bob = auth("alice"), auth("bob")
    client = app.test_client()
    with db() as c:
        space = c.execute("INSERT INTO personal_storage(owner_id) VALUES ('alice') RETURNING id").fetchone()["id"]
        c.execute("INSERT INTO workspace_share VALUES (%s,'bob','viewer')",(space,))
        sid = c.execute("""INSERT INTO analysis_session(owner_id,storage_id) VALUES ('alice',%s) RETURNING id""",
                        (space,)).fetchone()["id"]
        rid = c.execute("""INSERT INTO analysis_run(session_id,storage_id,request_key,prompt,status,input_manifest_captured)
            VALUES (%s,%s,gen_random_uuid(),'draft','succeeded',true) RETURNING id""",(sid,space)).fetchone()["id"]
        c.execute("""INSERT INTO run_preview(run_id,path,kind,body) VALUES (%s,'a.md','markdown',%s)""",
                  (rid,b"# final <script>bad()</script>"))
        blob = uuid4()
        blobs.put(space,blob,BytesIO(b"initial draft"))
        c.execute("INSERT INTO run_input_file VALUES (%s,'a.md',%s,NULL,13,false)",(rid,blob))
    path = f"/runs/{rid}/files"
    history = path+"/history?path=a.md"
    page = client.get(history,headers=alice)
    assert page.status_code == 200 and "initial draft" in page.text and "&lt;script&gt;bad()" in page.text
    assert client.get(history, headers=bob).status_code == 404
    assert client.get(history+"&after=unknown", headers=alice).status_code == 404
    with db() as c:
        c.execute("UPDATE analysis_session SET shared_at=now() WHERE id=%s",(sid,))
    page = client.get(history,headers=bob)
    assert page.status_code == 200 and "initial draft" not in page.text
    assert client.get(history+f"&before={rid}/input", headers=bob).status_code == 404
    form = dict(path="a.md",destination="copy.md",version=f"{rid}/markdown")
    assert client.post(path+"/reuse",data=form,headers=bob).status_code == 403
    assert client.post(path+"/reuse",data=form,headers=alice).status_code == 303
    assert client.post(path+"/reuse",data=form,headers=alice).status_code == 409
    assert client.get(f"/storage/{space}/download?path=copy.md",headers=alice).data == b"# final <script>bad()</script>"
    with db() as c:
        c.execute("""UPDATE analysis_run SET report='{"title":"T","columns":["K","V"],"rows":[["k",1]]}'
                     WHERE id=%s""",(rid,))
        second = c.execute("""INSERT INTO analysis_run(session_id,storage_id,request_key,prompt,status,report)
            VALUES (%s,%s,gen_random_uuid(),'update','succeeded',
            '{"title":"T","columns":["K","V"],"rows":[["k",4]]}') RETURNING id""",(sid,space)).fetchone()["id"]
    report = client.get(f"/runs/{second}/files/history?path=report.json",headers=alice)
    assert report.status_code == 200 and "(+3)" in report.text
    with db() as c:
        c.execute("UPDATE analysis_session SET expires_at=now() WHERE id=%s",(sid,))
    assert client.get(history,headers=alice).status_code == 404
    print("Authorized history, escaping, retained input isolation, reuse and expiry passed.")


if __name__ == "__main__":
    main()

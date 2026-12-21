"""Multiple independent schedule keys, publication binding and template visibility."""
from smoke import app, db
from service import schedules


def main():
    app.testing = True
    client = app.test_client()

    def get(path, actor="bob"):
        return client.get(path, auth=(actor, "pw"))

    def post(path, form, actor="bob"):
        return client.post(path, auth=(actor, "pw"), headers={"Origin": "https://test"}, data=form)

    with db() as c:
        storage = c.execute("INSERT INTO personal_storage(owner_id) VALUES ('alice') RETURNING id").fetchone()["id"]
        other = c.execute("INSERT INTO personal_storage(owner_id) VALUES ('alice') RETURNING id").fetchone()["id"]
        c.execute("INSERT INTO workspace_share VALUES (%s,'bob','editor'),(%s,'operator','viewer')", (storage,storage))

        def chat(owner, space):
            return c.execute("""INSERT INTO analysis_session(owner_id,storage_id,title)
                VALUES (%s,%s,'Private chat') RETURNING id""",(owner,space)).fetchone()["id"]

        source, peer, stranger = chat("bob",storage),chat("alice",storage),chat("alice",other)
        pid = c.execute("""INSERT INTO publication(owner_id,source_session,storage_id,readers,report)
            VALUES ('bob',%s,%s,'{alice}','{"title":"old"}') RETURNING id""", (source,storage)).fetchone()["id"]

    path = f"/schedules/{source}"
    form = dict(action="save",label="Morning",prompt="Private forecast",local_time="09:00",zone="UTC",weekday="0")
    assert post(path,form).status_code==303
    assert b"Add another schedule" in get(f"/schedules?sid={source}").data
    assert b"Private forecast" not in get(f"/schedules?sid={source}&new=1").data.split(b"</textarea>")[0]
    second = dict(form,new="1",label="Monthly",prompt="Compare revenue",weekday="m30",
                  publication_id=str(pid),retry_once="on")
    assert post(path,second,"alice").status_code==404
    assert post(path,second).status_code==303
    with db() as c:
        rows=c.execute("SELECT * FROM chat_schedule WHERE linked_session=%s ORDER BY label",(source,)).fetchall()
        assert len(rows)==2 and rows[1]["session_id"]==source and rows[1]["prompt"]=="Private forecast"
        wid=rows[0]["session_id"]
        assert wid!=source and rows[0]["month_day"]==30 and rows[0]["publication_id"]==pid
        c.execute("UPDATE chat_schedule SET next_at=now()")
    schedules.tick()
    with db() as c:
        runs=c.execute("SELECT * FROM analysis_run WHERE session_id=%s",(source,)).fetchall()
        assert len(runs)==2 and {r["prompt"] for r in runs}=={"Private forecast","Compare revenue"}
        for run in runs:
            c.execute("""UPDATE analysis_run SET status='succeeded',report=jsonb_build_object('title',prompt)
                        WHERE id=%s""",(run["id"],))
        assert c.execute("SELECT report FROM publication").fetchone()["report"]=={"title":"Compare revenue"}
        assert c.execute("SELECT count(*) AS n FROM published_version").fetchone()["n"]==1
    target=f"/schedules/{wid}"
    share=dict(action="share",label="Revenue")
    assert post(target,share).status_code==409
    with db() as c:
        share["revision"]=c.execute("SELECT xmin::text AS rev FROM chat_schedule WHERE session_id=%s",(wid,)).fetchone()["rev"]
    assert f'name="revision" value="{share["revision"]}"' in get("/schedules").text
    assert post(target,share,"alice").status_code==404
    assert post(target,share).status_code==303
    assert post(target,share).status_code==409
    with db() as c:
        template=c.execute("SELECT * FROM workflow_template").fetchone()
        assert template["owner_id"]=="bob" and template["month_day"]==30
        assert "watch_path" not in template and "saved_settings" not in template
        tid=template["id"]
    assert b"Compare revenue" not in get("/schedules","operator").data
    main_page=get("/schedules","alice").data
    assert b"Compare revenue" in main_page and b"Private forecast" not in main_page
    copy=f"/schedules?sid={peer}&new=1&template={tid}"
    assert get(f"/schedules?sid={stranger}&new=1&template={tid}","alice").status_code==404
    editor=get(copy,"alice")
    assert b"Compare revenue" in editor.data and b'value="m30" selected' in editor.data
    assert b'name="retry_once" checked' not in editor.data and b"publication_id" not in editor.data
    assert post(f"/schedules/{peer}",dict(form,new="1",label="Copy",prompt="Edited copy"),"alice").status_code==303
    remove=f"/schedules/templates/{tid}/remove"
    assert post(remove,{},"operator").status_code==404
    with db() as c:
        c.execute("INSERT INTO account_observation(owner_id,state) VALUES ('bob','DISABLED')")
    assert get(copy,"alice").status_code==404
    with db() as c:
        c.execute("DELETE FROM account_observation")
    assert post(remove,{},"alice").status_code==303
    assert get(copy,"alice").status_code==404
    assert b"Edited copy" in get("/schedules","alice").data

    assert post(target,share).status_code==303
    assert post(path,dict(action="stop")).status_code==303
    assert get(f"/schedules?sid={wid}").status_code==200
    assert post(target,dict(form,independent="on",label="Independent")).status_code==303
    with db() as c:
        c.execute("DELETE FROM analysis_session WHERE id=%s",(source,))
    assert b"Independent workflow" in get(f"/schedules?sid={wid}").data
    assert post(f"/storage/{storage}/sharing",dict(member="bob",role="viewer"),"alice").status_code==302
    with db() as c:
        assert not c.execute("SELECT 1 FROM workflow_template").fetchone()
        assert not c.execute("SELECT 1 FROM chat_schedule WHERE owner_id='bob'").fetchone()
    print("Multiple schedule keys, reports, template review, role gates and copy isolation passed.")


if __name__=="__main__":
    main()

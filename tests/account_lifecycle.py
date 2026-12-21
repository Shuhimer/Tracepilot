"""Independent account authority, disabled owners and recoverable directory outages."""
import os
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch
from uuid import uuid4

from smoke import app, db
from service import account_status as accounts, controller, notification_sender, schedules


def main():
    client = app.test_client()
    status = {"alice":"ACTIVE","bob":"ACTIVE","operator":"ACTIVE"}
    provider = Mock(status=lambda uid: status.get(uid,"UNKNOWN"))
    path = "/admin/accounts"

    def request(data=None, user="operator"):
        return client.open(path, method="GET" if data is None else "POST", data=data,
                           headers={"Origin":"https://test"},auth=(user,"pw"))

    assert request().status_code==200 and request(user="bob").status_code==403
    with db() as c:
        space = c.execute("INSERT INTO personal_storage(name,owner_id) VALUES ('Team','alice') RETURNING id").fetchone()["id"]
        other = c.execute("INSERT INTO personal_storage(name,owner_id) VALUES ('A','bob') RETURNING id").fetchone()["id"]
        c.execute("INSERT INTO workspace_share VALUES (%s,'bob','editor'),(%s,'alice','viewer')",(space,other))
        sid=c.execute("INSERT INTO analysis_session(owner_id,storage_id) VALUES ('alice',%s) RETURNING id",(space,)).fetchone()["id"]
        c.execute("""INSERT INTO chat_schedule(session_id,linked_session,storage_id,owner_id,prompt,local_time,zone,next_at)
                     VALUES (%s,%s,%s,'alice','private','12:00','UTC',now())""", (sid,sid,space))
        c.execute("INSERT INTO notification_subscription VALUES ('alice','messenger','failed','en')")
        c.execute("""INSERT INTO personal_token(storage_id,owner_id,label,digest,expires_at)
                     VALUES (%s,'alice','test',repeat('x',32)::bytea,now()+interval '1 day')""", (space,))
        pub=c.execute("""INSERT INTO publication(owner_id,storage_id,source_session,report)
                     VALUES ('alice',%s,%s,'{"title":"Test"}') RETURNING id""",(space,sid)).fetchone()["id"]

    os.environ[accounts.VARIABLE]="authority:factory"
    with patch.dict("sys.modules",{"authority":Mock(factory=lambda:provider)}):
        assert request().status_code==200
        provider.status=Mock(side_effect=RuntimeError("Unavailable"))
        assert request().status_code==503
        schedules.tick()
        with db() as c:
            assert c.execute("SELECT next_at<=now() AS due FROM chat_schedule").fetchone()["due"]
            assert not c.execute("SELECT id FROM analysis_run").fetchone()
            c.execute("UPDATE account_observation SET retry_after=NULL")
        provider.status=lambda owner:status[owner]
        schedules.tick()
        with db() as c:
            rid=c.execute("SELECT id FROM claim_analysis()").fetchone()["id"]
            c.execute("UPDATE analysis_run SET status='failed' WHERE id=%s",(rid,))
            c.execute("UPDATE chat_schedule SET next_at=now(),alert=NULL")
            second=c.execute("SELECT submit_analysis('alice',%s,%s,'queued') AS id",(sid,uuid4())).fetchone()["id"]
        messenger=Mock()
        config=("https://test",{"messenger":messenger})
        status["alice"]="UNKNOWN"
        assert notification_sender.deliver_one(config)
        with db() as c:
            assert c.execute("SELECT attempts FROM notification_outbox").fetchone()["attempts"]==0
            c.execute("UPDATE notification_outbox SET available_at=now()")
        form={"owner":"alice","action":"transfer","successor":"bob","confirm_name":"Team","workspace":str(space)}
        assert request(form).status_code==409
        status["alice"]="DISABLED"
        assert client.get("/",auth=("alice","pw")).status_code==403
        assert notification_sender.deliver_one(config)
        messenger.send.assert_not_called()
        schedules.tick()
        assert accounts.verified_owner() is None
        with db() as c:
            assert c.execute("SELECT next_at,alert FROM chat_schedule").fetchone()=={"next_at":None,"alert":"disabled"}
            assert c.execute("SELECT status FROM analysis_run WHERE id=%s",(second,)).fetchone()["status"]=="canceled"
            assert not c.execute("SELECT * FROM notification_subscription").fetchone()
            recovering=c.execute("""INSERT INTO analysis_run(storage_id,session_id,request_key,prompt,status)
                VALUES (%s,%s,gen_random_uuid(),'test','running') RETURNING id""",(space,sid)).fetchone()["id"]
        from kubernetes.client.exceptions import ApiException
        batch=Mock()
        batch.read_namespaced_job.side_effect=ApiException(status=404)
        controller.reconcile(None,batch,recovering)
        batch.create_namespaced_job.assert_not_called()
        page=request()
        assert b"Disabled" in page.data and b"private" not in page.data
        assert request(dict(owner="alice",action="suspend")).status_code==303
        assert request(dict(owner="alice",action="unpublish",publication=str(pub))).status_code==303
        assert request(dict(owner="alice",action="remove",workspace=str(other))).status_code==303
        assert request(dict(form,confirm_name="stale")).status_code==409
        assert request(form).status_code==303
        with db() as c:
            assert c.execute("SELECT owner_id FROM personal_storage WHERE id=%s",(space,)).fetchone()["owner_id"]=="bob"
            assert not c.execute("SELECT * FROM workspace_share").fetchone()
            assert not c.execute("SELECT * FROM personal_token").fetchone()
            assert not c.execute("SELECT * FROM publication").fetchone()
            assert c.execute("SELECT status FROM analysis_run WHERE id=%s",(recovering,)).fetchone()["status"]=="canceled"
            assert {r["action"] for r in c.execute("SELECT action FROM workspace_audit")} >= {
                "ownership_transferred","token_revoked","member_removed","account_cleanup","report_unpublished"}
        with db() as c:
            account = c.execute("INSERT INTO personal_storage(name,owner_id) VALUES ('Disabled','alice') RETURNING id").fetchone()["id"]
            c.execute("INSERT INTO personal_token(storage_id,owner_id,label,digest,expires_at) VALUES (%s,'alice','test',repeat('a',32)::bytea,now()+interval '1 day')",(account,))
        provider.last_active_at = lambda owner: datetime.now(timezone.utc)-timedelta(days=120)
        accounts.review_next()
        assert b"alice" in client.get(path+"?idle=90",auth=("operator","pw")).data
        assert b"alice" not in client.get(path+"?idle=180",auth=("operator","pw")).data
        with db() as c:
            assert not c.execute("SELECT * FROM personal_token").fetchone()
        assert request(dict(owner="alice",action="delete",workspace=str(account),confirm_name="Disabled")).status_code==303
        with db() as c:
            assert not c.execute("SELECT * FROM personal_storage WHERE id=%s",(account,)).fetchone()
    print("Account authority outage, admission, cancellation, delivery, transfer and cleanup passed.")


if __name__ == "__main__":
    main()

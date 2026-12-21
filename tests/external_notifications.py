"""Check opt-in, sender routing, retry and revocation on a migrated test DB."""
from concurrent.futures import ThreadPoolExecutor
import os
from unittest.mock import Mock, patch

from cancel_run import auth
from smoke import app, db
from service import notification_sender as sender


def main():
    client = app.test_client()
    alice = auth("alice")

    def subscribe(*items):
        return client.post("/notifications/subscriptions", headers=alice,
                           data={"subscription": list(items)}).status_code

    os.environ.pop("TRACEPILOT_NOTIFICATION_CHANNELS", None)
    assert subscribe() == 404
    assert "External notifications" not in client.get("/notifications", headers=alice).text
    os.environ.update(TRACEPILOT_NOTIFICATION_CHANNELS="email,messenger",
                      TRACEPILOT_MESSENGER_PROVIDER="notify_fixture:provider",
                      TRACEPILOT_SMTP_HOST="mail.test", TRACEPILOT_SMTP_FROM="sender@test",
                      TRACEPILOT_SMTP_RECIPIENTS='{"alice":"alice@test"}')
    messenger = Mock()
    with patch.dict("sys.modules", {"notify_fixture": Mock(provider=lambda: messenger)}):
        config = sender.configuration()
    assert subscribe("other") == 400
    alice["Accept-Language"] = "ko"
    assert subscribe("messenger:failed", "email:question", "messenger:completed") == 303
    assert 'value="email:question" checked' in client.get("/notifications", headers=alice).text
    assert 'value="email:question" checked' not in client.get("/notifications", headers=auth("bob")).text
    with db() as c:
        space = c.execute("INSERT INTO personal_storage(owner_id) VALUES ('bob') RETURNING id").fetchone()["id"]
        c.execute("INSERT INTO workspace_share VALUES (%s,'alice','editor')", (space,))
        sid = c.execute("""INSERT INTO analysis_session(storage_id,owner_id)
            VALUES (%s,'alice') RETURNING id""", (space,)).fetchone()["id"]
        c.execute("""INSERT INTO chat_schedule(session_id,linked_session,storage_id,owner_id,prompt,local_time,zone,next_at)
                     VALUES (%s,%s,%s,'alice','private','12:00','UTC',now())""", (sid,sid,space))

    def finish(status="failed", schedule=False, retry=False, minutes=1):
        with db() as c:
            rid = c.execute("""INSERT INTO analysis_run(session_id,storage_id,request_key,status,prompt,started_at)
                VALUES (%s,%s,gen_random_uuid(),'running','private',now()-make_interval(mins=>%s))
                RETURNING id""", (sid,space,minutes)).fetchone()["id"]
            if schedule:
                c.execute("UPDATE chat_schedule SET last_run=%s,retry_once=%s", (rid,retry))
            c.execute("UPDATE analysis_run SET status=%s WHERE id=%s", (status,rid))
            return rid

    finish()
    finish("succeeded")
    finish(schedule=True, retry=True)
    assert not sender.deliver_one(config)
    rid = finish(schedule=True)
    with ThreadPoolExecutor(2) as pool:
        assert sum(pool.map(sender.deliver_one, (config, config))) == 1
    messenger.send.assert_called_once()
    event = messenger.send.call_args.kwargs
    assert set(event) == {"owner_id", "event", "event_id", "url"}
    assert event["event"] == "failed" and event["owner_id"] == "alice"
    assert event["url"] == f"https://test/sessions/{sid}?around={rid}#run-{rid}"
    assert not sender.deliver_one(config)

    def question():
        with db() as c:
            return c.execute("""INSERT INTO analysis_run(session_id,storage_id,request_key,status,prompt,interaction)
                VALUES (%s,%s,gen_random_uuid(),'succeeded','private','{"question":"hidden"}') RETURNING id""",
                (sid,space)).fetchone()["id"]

    q = question()
    with patch.object(sender.smtplib, "SMTP") as smtp:
        assert sender.deliver_one(config)
        transport = smtp.return_value.__enter__.return_value
        transport.starttls.assert_called_once()
        message = transport.send_message.call_args.args[0]
        assert message["To"] == "alice@test" and str(q) in message.get_content()
        assert "내 답변 필요" in message["Subject"]
        assert "hidden" not in str(message) and "private" not in str(message)
        q = question()
        with db() as c:
            c.execute("""INSERT INTO analysis_run(session_id,storage_id,request_key,status,prompt)
                VALUES (%s,%s,%s,'succeeded','reply')""", (sid,space,q))
        assert sender.deliver_one(config)
        transport.send_message.assert_called_once()

    finish("succeeded", minutes=11)
    messenger.send.side_effect = OSError("unavailable")
    assert sender.deliver_one(config)
    first = messenger.send.call_args.kwargs
    assert first["event"] == "completed" and not sender.deliver_one(config)
    with db() as c:
        c.execute("UPDATE notification_outbox SET available_at=now()")
    messenger.send.side_effect = None
    assert sender.deliver_one(config) and first == messenger.send.call_args.kwargs
    messenger.send.reset_mock()
    finish("succeeded", minutes=11)
    assert subscribe("messenger:failed") == 303 and not sender.deliver_one(config)
    finish(schedule=True)
    with db() as c:
        c.execute("DELETE FROM workspace_share WHERE storage_id=%s", (space,))
    assert sender.deliver_one(config)
    messenger.send.assert_not_called()
    print("External subscriptions, terminal events, transport, retries, suppression and ownership passed.")


if __name__ == "__main__":
    main()

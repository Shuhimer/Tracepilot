"""Deliver opt-in user notifications from a supervised process outside the web service."""

from email.message import EmailMessage
import json
import logging
import os
import re
import smtplib
import ssl
import time
from urllib.parse import urlsplit

from . import account_status
from .db import db
from .i18n import messages
from .notifications import EVENTS, VISIBLE, available_channels
from .site_identity import load_provider


def mailbox(value):
    # Allow one bare address only. A display name, list or header is not a target.
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9._+%-]+@[a-zA-Z0-9.-]+", value):
        raise ValueError("A single bare SMTP address is required.")
    return value


class EmailSender:
    def __init__(self):
        self.host = os.environ["TRACEPILOT_SMTP_HOST"]
        self.port = int(os.getenv("TRACEPILOT_SMTP_PORT", "587"))
        self.sender = mailbox(os.environ["TRACEPILOT_SMTP_FROM"])
        self.user = os.getenv("TRACEPILOT_SMTP_USER")
        self.password = os.getenv("TRACEPILOT_SMTP_PASSWORD")
        if bool(self.user) != bool(self.password):
            raise ValueError("Set both SMTP credentials or neither.")
        recipients = json.loads(os.environ["TRACEPILOT_SMTP_RECIPIENTS"])
        if not isinstance(recipients, dict) or not recipients:
            raise ValueError("Configure the SMTP account-to-address map.")
        self.recipients = {key: mailbox(value) for key, value in recipients.items()}
        self.context = ssl.create_default_context()

    def send(self, *, owner_id, event_id, event, url, language):
        recipient = self.recipients.get(owner_id)
        if not recipient:
            raise ValueError("Unmapped notification account.")
        message = EmailMessage()
        message["From"] = self.sender
        message["To"] = recipient
        message["Subject"] = "TracePilot · " + messages(language).get(EVENTS[event], EVENTS[event])
        message["Message-ID"] = f"<{event_id}@{self.sender.split('@')[1]}>"
        message.set_content(url)
        with smtplib.SMTP(self.host, self.port, timeout=8) as smtp:
            smtp.starttls(context=self.context)
            if self.user:
                smtp.login(self.user, self.password)
            smtp.send_message(message)


def configuration():
    origin = os.environ["PUBLIC_ORIGIN"].rstrip("/")
    parts = urlsplit(origin)
    if (parts.scheme != "https" or not parts.hostname or parts.username is not None or parts.port == 0
            or parts.path or any(char in origin for char in "\\?#") or not origin.isascii()
            or any(ord(ch) <= 32 or ord(ch) == 127 for ch in origin)):
        raise ValueError("A public HTTPS origin is required.")
    channels = available_channels()
    senders = {}
    if "email" in channels:
        senders["email"] = EmailSender()
    if "messenger" in channels:
        name = "TRACEPILOT_MESSENGER_PROVIDER"
        senders["messenger"] = load_provider(os.environ[name], name, ("send",))
    if not senders:
        raise ValueError("Enable at least one external notification channel.")
    return origin, senders


def deliver_one(config):
    origin, senders = config
    with db() as c:
        c.execute("DELETE FROM notification_outbox WHERE created_at < now()-interval '24 hours'")
        row = c.execute("""WITH next_event AS (
            SELECT event_id FROM notification_outbox WHERE available_at<=now() AND channel=ANY(%s)
            ORDER BY available_at,event_id LIMIT 1 FOR UPDATE SKIP LOCKED
        ) UPDATE notification_outbox o SET attempts=o.attempts+1,available_at=now()+interval '2 minutes'
        FROM next_event WHERE o.event_id=next_event.event_id RETURNING o.*""", (list(senders),)).fetchone()
        if not row:
            return False
        key = row["event_id"], row["attempts"]
    if account_status.configured():
        state = account_status.status(row["owner_id"])
        if state != account_status.ACTIVE:
            with db() as c:
                account_status.observe(c, row["owner_id"], state)
                if state == account_status.DISABLED:
                    c.execute("DELETE FROM notification_subscription WHERE owner_id=%s", (row["owner_id"],))
                else:
                    # Defer without consuming an attempt on a provider outage.
                    c.execute("""UPDATE notification_outbox SET attempts=attempts-1,
                                 available_at=now()+interval '1 minute' WHERE event_id=%s AND attempts=%s""", key)
            return True
    # After committing the lease, recheck both the subscription and the inbox's
    # access / expiry / response conditions. Never hold locks during transport.
    with db() as c:
        target = c.execute("""SELECT a.id,r.id AS run, (
                SELECT sub.language FROM notification_outbox o
                JOIN notification_subscription sub USING (owner_id,channel,event)
                WHERE o.event_id=%s AND o.attempts=%s
            ) AS language """ + VISIBLE + " AND n.id=%s",
            (*key, row["owner_id"], row["notice_id"])).fetchone()
        if not target or not target["language"] or row["attempts"] > 8:
            c.execute("DELETE FROM notification_outbox WHERE event_id=%s AND attempts=%s", key)
            return True
    url = f"{origin}/sessions/{target['id']}?around={target['run']}#run-{target['run']}"
    options = {"language": target["language"]} if row["channel"] == "email" else {}
    try:
        delivered = senders[row["channel"]].send(
            owner_id=row["owner_id"], event_id=str(row["event_id"]), event=row["event"], url=url, **options
        ) is not False
    except Exception:
        # Third-party exceptions may contain recipient addresses or credentials.
        delivered = False
    with db() as c:
        if delivered or row["attempts"] >= 8:
            c.execute("DELETE FROM notification_outbox WHERE event_id=%s AND attempts=%s", key)
            if not delivered:
                logging.warning("Notification delivery exhausted for %s on %s", key[0], row["channel"])
        else:
            c.execute("""UPDATE notification_outbox SET available_at=now()+make_interval(secs=>%s)
                         WHERE event_id=%s AND attempts=%s""", (5 * 2**(row["attempts"]-1), *key))
    return True


if __name__ == "__main__":
    config = configuration()
    while True:
        if not deliver_one(config):
            time.sleep(5)

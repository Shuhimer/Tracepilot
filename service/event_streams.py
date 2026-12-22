"""Status streams of API runs. All streams of a process share one database query every two seconds.

A web process keeps few and short streams, because each one occupies a thread. The optional stream server
(service.stream_server) serves nothing else and keeps many for minutes."""
from collections import Counter
import json
import logging
import os
import random
import re
from threading import Event, Lock, Thread
import time

from flask import Response, stream_with_context
from werkzeug.exceptions import HTTPException, TooManyRequests

from . import personal_tokens
from .db import db
from .site_identity import ProviderUnavailable

INTERVAL = 2
ACTIVE = ("queued", "running")


def dedicated():
    return os.getenv("TRACEPILOT_STREAM_SERVER") == "true"


def number(name, default):
    value = os.getenv(name, "")
    return int(value) if re.fullmatch(r"[1-9][0-9]{0,3}", value) else default


def limits():
    """Open streams for the process and for one token, seconds per stream and seconds between keepalives."""
    large = dedicated()
    return (number("TRACEPILOT_API_STREAMS", 300 if large else 3), number("TRACEPILOT_API_STREAMS_PER_TOKEN", 50) if large else 2,
            600 if large else 8, 15 if large else 2)


class Stream:
    def __init__(self, run, owner, storage, token, row):
        self.run, self.owner, self.storage, self.token = run, owner, storage, token
        self.row = row
        self.ended = False
        self.changed = Event()


class Hub:
    def __init__(self):
        self.lock = Lock()
        self.streams = set()
        self.tokens = Counter()
        self.polling = False
        self.warned = float("-inf")
        self.checked = {}
        # The stream server replaces this, so that streams end as soon as it is told to stop.
        self.stopping = lambda: False

    def enter(self, stream):
        most, each, *_ = limits()
        with self.lock:
            full = len(self.streams) >= most
            if full and time.monotonic() - self.warned > 60:
                self.warned = time.monotonic()
                logging.getLogger(__name__).warning("All %s API streams are in use", most)
            if full or self.tokens[stream.token] >= each:
                raise TooManyRequests(retry_after=5)
            self.streams.add(stream)
            self.tokens[stream.token] += 1
            if not self.polling:
                self.polling = True
                Thread(target=self.poll, name="api-streams", daemon=True).start()

    def leave(self, stream):
        with self.lock:
            if stream in self.streams:
                self.streams.remove(stream)
                self.tokens[stream.token] -= 1
                self.tokens += Counter()

    def poll(self):
        while True:
            time.sleep(INTERVAL)
            with self.lock:
                streams = list(self.streams)
                if not streams:
                    self.polling = False
                    self.checked.clear()
                    return
            try:
                rows = {} if self.stopping() else self.read(streams)
            except Exception:
                # Clients connect again and learn from that answer whether the service works.
                logging.getLogger(__name__).warning("Could not read the status of API streams", exc_info=True)
                rows = {}
            for index, stream in enumerate(streams):
                row = rows.get(index)
                if row is None:
                    stream.ended = True
                elif row != stream.row:
                    stream.row = row
                else:
                    continue
                stream.changed.set()

    @staticmethod
    def read(streams):
        from .api_actions import statuses
        with db() as c:
            valid = {(row["id"], row["owner_id"], row["storage_id"]) for row in c.execute("""SELECT id,owner_id,storage_id FROM personal_token
                WHERE id=ANY(%s) AND expires_at>clock_timestamp()""", (list({stream.token for stream in streams}),))}
            rows = statuses(c, [(stream.run, stream.owner, stream.storage) for stream in streams])
        return {index: row for index, row in rows.items()
                if (streams[index].token, streams[index].owner, streams[index].storage) in valid}

    def allowed(self, owner, age):
        """Whether the account is still active. Streams of one owner share an answer that is younger than age seconds."""
        if time.monotonic() - self.checked.get(owner, float("-inf")) >= age:
            try:
                if not personal_tokens.active(owner):
                    return False
            except (HTTPException, ProviderUnavailable):
                return False
            self.checked[owner] = time.monotonic()
        return True


hub = Hub()


def message(row):
    # Spread reconnections after a restart. Raw chat output is never sent.
    return f"retry: {random.randint(2000, 5000)}\nevent: status\ndata: {json.dumps(row, default=str)}\n\n"


def events(stream):
    *_, lifetime, keepalive = limits()
    now = time.monotonic()
    end, check = now + lifetime, now + keepalive
    row = stream.row
    yield message(row)
    while row["status"] in ACTIVE and (now := time.monotonic()) < end:
        stream.changed.wait(max(0, min(check, end) - now))
        stream.changed.clear()
        if stream.ended:
            return
        due = time.monotonic() >= check
        if due:
            if not hub.allowed(stream.owner, keepalive):
                return
            check = time.monotonic() + keepalive
        if stream.row != row:
            row = stream.row
            yield message(row)
        elif due:
            # Also finds out whether the client is still there.
            yield ": keepalive\n\n"


def respond(run, owner, storage, token, row):
    stream = Stream(run, owner, storage, token, row)
    hub.enter(stream)
    response = Response(stream_with_context(events(stream)), mimetype="text/event-stream", headers={"X-Accel-Buffering": "no"})
    # Runs even when the client leaves before the first event.
    response.call_on_close(lambda: hub.leave(stream))
    return response

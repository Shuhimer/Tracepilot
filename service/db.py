"""Database connections and run-scoped worker credentials."""

import hashlib
import hmac
import os

import psycopg
from psycopg.rows import dict_row


def db(*, row_factory=dict_row):
    return psycopg.connect(os.environ["DATABASE_URL"], row_factory=row_factory)


def token(run):
    return hmac.new(os.environ["WORKER_SECRET"].encode(), str(run).encode(), hashlib.sha256).hexdigest()

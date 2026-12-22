"""gunicorn settings of the optional stream server: gunicorn -c python:service.stream_server service.app:app

One process with a thread for each stream. The threads wait almost all the time."""
import os

os.environ["TRACEPILOT_STREAM_SERVER"] = "true"

from service import event_streams  # noqa: E402

bind = "0.0.0.0:8080"
workers = 1
worker_class = "gthread"
# Some more, so that health checks and refusals are answered when all streams are in use.
threads = event_streams.limits()[0] + 10
worker_connections = threads + 200
timeout = 60
graceful_timeout = 15
control_socket_disable = True


def post_worker_init(worker):
    event_streams.hub.stopping = lambda: not worker.alive

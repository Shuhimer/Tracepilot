"""Optional, short-lived worker metrics from Kubernetes Metrics Server."""
from decimal import Decimal, InvalidOperation
import logging
import os
import re
import time
from uuid import UUID

from kubernetes import client
from .db import db

_last_poll = 0.0
_QUANTITY = re.compile(r'^([0-9]+(?:\.[0-9]+)?)(n|u|m|Ki|Mi|Gi|Ti|K|M|G|T)?$')


def quantity(value):
    match = _QUANTITY.fullmatch(str(value))
    if not match:
        raise ValueError('invalid resource quantity')
    number = Decimal(match.group(1))
    suffix = match.group(2)
    scale = {None: 1, 'n': Decimal('1e-9'), 'u': Decimal('1e-6'), 'm': Decimal('1e-3'),
             'Ki': 1024, 'Mi': 1024**2, 'Gi': 1024**3, 'Ti': 1024**4,
             'K': 1000, 'M': 1000**2, 'G': 1000**3, 'T': 1000**4}[suffix]
    return float(number * scale)


def collect(core, namespace, *, force=False):
    """Refresh one namespace. Kubernetes RBAC is optional and failures never stop jobs."""
    global _last_poll
    enabled = os.environ.get('RUNTIME_METRICS_ENABLED', '').lower() in ('1', 'true')
    now = time.monotonic()
    if not force and now - _last_poll < 30:
        return
    _last_poll = now
    with db() as c:
        # Only one controller publishes a sample at a time, including failures.
        locked = c.execute('SELECT pg_try_advisory_xact_lock(%s) AS acquired', (51983422,)).fetchone()
        if not locked['acquired']:
            return
        override = c.execute('SELECT metrics_enabled FROM system_settings WHERE singleton').fetchone()['metrics_enabled']
        if override is not None:
            enabled = override
        status = 'disabled'
        samples = []
        if enabled:
            try:
                pods = core.list_namespaced_pod(namespace, label_selector='app=analysis-run', _request_timeout=5).items
                owners = {}
                for pod in pods:
                    for owner in pod.metadata.owner_references or []:
                        if owner.controller and owner.kind == 'Job' and owner.name.startswith('run-'):
                            try: rid = str(UUID(owner.name[4:]))
                            except ValueError: continue
                            owners[pod.metadata.name] = (rid, str(owner.uid))
                metrics = client.CustomObjectsApi().list_namespaced_custom_object(
                    'metrics.k8s.io', 'v1beta1', namespace, 'pods', label_selector='app=analysis-run', _request_timeout=5)
                runs = c.execute("SELECT id::text,job_uid FROM analysis_run WHERE status='running' AND job_uid IS NOT NULL").fetchall()
                allowed = {r['id']: r['job_uid'] for r in runs}
                for item in metrics.get('items', []):
                    run = owners.get(item.get('metadata', {}).get('name'))
                    if not run or allowed.get(run[0]) != run[1]: continue
                    container = next((x for x in item.get('containers', []) if x.get('name') == 'analysis'), None)
                    if not container: continue
                    usage = container['usage']
                    samples.append((run[0], item['timestamp'], quantity(usage['cpu']) * 1000,
                                    quantity(usage['memory']) / 1024**2))
                status = 'available'
            except Exception:
                # Metrics Server and its RBAC may be absent; never break reconciliation.
                logging.warning('Runtime metrics are unavailable', exc_info=True)
                status = 'unavailable'
                samples = []
        c.execute('DELETE FROM runtime_metrics_sample')
        for sample in samples:
            c.execute('''INSERT INTO runtime_metrics_sample(run_id,sampled_at,cpu_millis,memory_mib)
                VALUES (%s,%s,%s,%s) ON CONFLICT (run_id) DO UPDATE SET sampled_at=excluded.sampled_at,
                cpu_millis=excluded.cpu_millis,memory_mib=excluded.memory_mib''', sample)
        c.execute('UPDATE runtime_metrics_state SET status=%s,checked_at=now() WHERE singleton', (status,))

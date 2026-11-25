"""Immutable workspace objects. DB manifests determine the visible version."""
import os
from pathlib import Path
from functools import lru_cache

@lru_cache
def s3():
    import boto3
    return boto3.client("s3", endpoint_url=os.getenv("S3_ENDPOINT") or None)

def put(storage, blob, data):
    key = f"spaces/{storage}/{blob}"
    if os.getenv("S3_BUCKET"):
        s3().put_object(Bucket=os.environ["S3_BUCKET"],Key=key,Body=data)
    else:
        path = Path(os.environ["BLOB_ROOT"]) / key
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_bytes(data)

def read(storage, blob):
    key = f"spaces/{storage}/{blob}"
    if os.getenv("S3_BUCKET"):
        stream = s3().get_object(Bucket=os.environ["S3_BUCKET"],Key=key)["Body"]
        try: return stream.read()
        finally: stream.close()
    return (Path(os.environ["BLOB_ROOT"]) / key).read_bytes()

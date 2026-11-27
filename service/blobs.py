"""Immutable workspace objects. DB manifests determine the visible version."""
import os
import shutil
from pathlib import Path
from functools import lru_cache

from .file_limits import IO_CHUNK


@lru_cache
def s3():
    import boto3
    return boto3.client("s3", endpoint_url=os.getenv("S3_ENDPOINT") or None)


def put(storage, blob, source):
    key = f"spaces/{storage}/{blob}"
    if os.getenv("S3_BUCKET"):
        from boto3.s3.transfer import TransferConfig
        s3().upload_fileobj(source, os.environ["S3_BUCKET"], key, Config=TransferConfig(use_threads=False))
    else:
        path = Path(os.environ["BLOB_ROOT"]) / key
        path.parent.mkdir(parents=True,exist_ok=True)
        with path.open("xb") as output:
            try:
                shutil.copyfileobj(source, output, IO_CHUNK)
            except Exception:
                path.unlink(missing_ok=True)
                raise


def open_blob(storage, blob):
    key = f"spaces/{storage}/{blob}"
    if os.getenv("S3_BUCKET"):
        result=s3().get_object(Bucket=os.environ["S3_BUCKET"],Key=key)
        return result["Body"],result["ContentLength"]
    stream=(Path(os.environ["BLOB_ROOT"]) / key).open("rb")
    return stream,os.fstat(stream.fileno()).st_size

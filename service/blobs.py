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


def inventory(storage):
    """Only immutable UUID keys created by put() belong to this workspace."""
    from datetime import datetime, timezone
    from uuid import UUID
    prefix = f"spaces/{storage}/"
    if os.getenv("S3_BUCKET"):
        pages = s3().get_paginator("list_objects_v2").paginate(Bucket=os.environ["S3_BUCKET"], Prefix=prefix)
        entries = ((obj["Key"][len(prefix):], obj["Size"], obj["LastModified"])
                   for page in pages for obj in page.get("Contents", []))
    else:
        root = Path(os.environ["BLOB_ROOT"]) / prefix
        if not root.exists():
            return
        def local_entries():
            for path in root.iterdir():
                if path.is_symlink() or not path.is_file():
                    continue
                try:
                    stat = path.stat()
                except FileNotFoundError:
                    continue
                yield path.name, stat.st_size, datetime.fromtimestamp(stat.st_mtime, timezone.utc)
        entries = local_entries()
    for name, size, modified in entries:
        try:
            blob = UUID(name)
        except ValueError:
            continue
        if str(blob) == name:
            yield blob, size, modified


def remove(storage, blob):
    key = f"spaces/{storage}/{blob}"
    if os.getenv("S3_BUCKET"):
        s3().delete_object(Bucket=os.environ["S3_BUCKET"], Key=key)
    else:
        (Path(os.environ["BLOB_ROOT"]) / key).unlink(missing_ok=True)


def remove_workspace(storage):
    """Remove live and unreferenced objects for a deleted workspace."""
    for blob, _, _ in inventory(storage):
        remove(storage, blob)


def open_slice(storage, blob, start, stop, total):
    """Read one closed interval of a frozen input. The caller checks bounds."""
    length = stop - start + 1
    key = f"spaces/{storage}/{blob}"
    if os.getenv("S3_BUCKET"):
        obj = s3().get_object(Bucket=os.environ["S3_BUCKET"], Key=key, Range=f"bytes={start}-{stop}")
        if obj.get("ContentRange") != f"bytes {start}-{stop}/{total}" or obj["ContentLength"] != length:
            obj["Body"].close()
            raise OSError("Invalid range response from object storage")
        return obj["Body"], length
    # The normal response iterator reads until EOF, so give it a bounded stream.
    from werkzeug.wsgi import LimitedStream
    stream, actual = open_blob(storage, blob)
    if actual != total:
        stream.close()
        raise OSError("Input size no longer matches the manifest")
    stream.seek(start)

    class Slice(LimitedStream):
        def close(self):
            stream.close()
            super().close()

    return Slice(stream, length), length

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


def begin(storage, blob):
    """Start an object that arrives in parts. Nothing is visible under its key before finish()."""
    if os.getenv("S3_BUCKET"):
        return s3().create_multipart_upload(Bucket=os.environ["S3_BUCKET"], Key=f"spaces/{storage}/{blob}")["UploadId"]


def append(storage, blob, remote, number, offset, data):
    """Store one part. Repeating a part replaces it."""
    key = f"spaces/{storage}/{blob}"
    if os.getenv("S3_BUCKET"):
        saved = s3().upload_part(Bucket=os.environ["S3_BUCKET"], Key=key, UploadId=remote, PartNumber=number, Body=data)
        # Storage that keeps part checksums expects them again in finish().
        return {"PartNumber": number, "ETag": saved["ETag"],
                **{name: value for name, value in saved.items() if name.startswith("Checksum") and name != "ChecksumType"}}
    path = Path(os.environ["BLOB_ROOT"]) / (key + ".part")
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(os.open(path, os.O_WRONLY | os.O_CREAT, 0o666), "wb") as output:
        output.seek(offset)
        output.write(data)
    return {"PartNumber": number}


def finish(storage, blob, remote, parts, size):
    """Turn the parts into the object. A repeated call succeeds if an earlier one did."""
    key = f"spaces/{storage}/{blob}"
    if os.getenv("S3_BUCKET"):
        from botocore.exceptions import ClientError
        target = {"Bucket": os.environ["S3_BUCKET"], "Key": key}
        try:
            s3().complete_multipart_upload(**target, UploadId=remote, MultipartUpload={"Parts": parts})
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") != "NoSuchUpload":
                raise
        if s3().head_object(**target)["ContentLength"] != size:
            raise OSError("Unexpected object size")
        return
    path = Path(os.environ["BLOB_ROOT"]) / key
    partial = path.with_name(path.name + ".part")
    if (partial if partial.exists() else path).stat().st_size != size:
        raise OSError("Unexpected object size")
    if partial.exists():
        partial.replace(path)


def abandon(storage, blob, remote, stored=False):
    """Remove the parts, or the object if it was finished."""
    key = f"spaces/{storage}/{blob}"
    if os.getenv("S3_BUCKET"):
        from botocore.exceptions import ClientError
        if not stored:
            try:
                s3().abort_multipart_upload(Bucket=os.environ["S3_BUCKET"], Key=key, UploadId=remote)
                return
            except ClientError as error:
                if error.response.get("Error", {}).get("Code") != "NoSuchUpload":
                    raise
    else:
        (Path(os.environ["BLOB_ROOT"]) / (key + ".part")).unlink(missing_ok=True)
    remove(storage, blob)


def size(storage, blob):
    key = f"spaces/{storage}/{blob}"
    if os.getenv("S3_BUCKET"):
        return s3().head_object(Bucket=os.environ["S3_BUCKET"], Key=key)["ContentLength"]
    return (Path(os.environ["BLOB_ROOT"]) / key).stat().st_size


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

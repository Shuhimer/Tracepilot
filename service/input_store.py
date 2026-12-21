"""A worker-local manifest reader. Never use user paths as remote URLs."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import urllib.parse
import urllib.request


class IncompleteInput(OSError):
    pass


def download(url, headers, path, target, *, expected=None, offset=None, digest=None):
    """Stream only the requested version or slice, rejecting partial transfers."""
    headers = dict(headers)
    if offset is not None:
        headers["Range"] = f"bytes={offset}-{offset + expected - 1}"
    req = urllib.request.Request(url + "/file?" + urllib.parse.urlencode({"path": path}), headers=headers)
    with urllib.request.urlopen(req, timeout=120) as source:
        if offset is not None and (source.status != 206 or
                not source.headers.get("Content-Range", "").startswith(f"bytes {offset}-{offset+expected-1}/")):
            raise OSError("Byte range unavailable")
        length = source.headers.get("Content-Length")
        if length is not None:
            if expected is not None and int(length) != expected:
                raise OSError("Unexpected input length")
            expected = int(length)
        copied = 0
        while chunk := source.read(1024 * 1024):
            target.write(chunk)
            copied += len(chunk)
            if digest is not None:
                digest.update(chunk)
        if expected is not None and copied != expected:
            raise IncompleteInput(path)


def materialize(task, root, url, headers):
    """One request per immutable input version. No shared inodes or cross-run state."""
    original = {}
    plan = task.get("input_plan", {})
    copies = plan.get("copies", {})
    deferred = plan.get("deferred", {})
    for entry in task["files"]:
        name = entry["path"]
        if name in deferred:
            continue
        path = root / name
        if Path(name).is_absolute() or not path.resolve().is_relative_to(root.resolve()):
            raise ValueError("invalid file path")
        path.parent.mkdir(parents=True, exist_ok=True)
        if name in copies:
            source = copies[name]
            original[name] = original[source]
            shutil.copyfile(root / source, path)
            continue
        digest = hashlib.sha256()
        with path.open("xb") as target:
            download(url, headers, name, target, digest=digest)
        original[name] = digest.digest()
    return original


def main():
    parser = argparse.ArgumentParser(description="Read deferred inputs from the current run's snapshot.")
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("list")
    fetch = actions.add_parser("cat")
    fetch.add_argument("path")
    fetch.add_argument("--offset", type=int, default=0)
    fetch.add_argument("--length", type=int)
    args = parser.parse_args()
    files = json.loads(Path(os.environ["TRACEPILOT_INPUT_LIST"]).read_text(encoding="utf-8"))
    if args.action == "list":
        print(json.dumps(files, ensure_ascii=False))
        return
    size = files.get(args.path)
    if size is None:
        parser.error("Unknown deferred input")
    length = args.length if args.length is not None else size - args.offset
    if args.offset < 0 or length < 1 or args.offset + length > size:
        parser.error("Range outside the captured file")
    download(os.environ["RUN_URL"], {"Authorization": "Bearer " + os.environ["RUN_TOKEN"]},
             args.path, sys.stdout.buffer, expected=length, offset=args.offset if length < size else None)


if __name__ == "__main__":
    main()

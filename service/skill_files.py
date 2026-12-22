"""Supporting files of a skill: scripts, reference documents and templates."""
import base64
from difflib import unified_diff
import hashlib
from io import BytesIO
import json
from pathlib import PurePosixPath
import zipfile

from flask import abort, g, make_response
from psycopg.errors import ForeignKeyViolation
from psycopg.types.json import Jsonb

from .db import db
from .i18n import tr

MAX_FILES = 30
MAX_BYTES = 1024 * 1024
TEXT = {".py", ".sql", ".sh", ".js", ".r", ".md", ".txt", ".csv", ".tsv", ".json", ".yaml", ".yml", ".html", ".css", ".svg"}
BINARY = {".png", ".jpg", ".jpeg", ".xlsx", ".docx", ".pptx", ".pdf"}
# Binary documents must look like their extension; compiled programs never do.
SIGNATURES = {".png": b"\x89PNG", ".jpg": b"\xff\xd8", ".jpeg": b"\xff\xd8", ".pdf": b"%PDF",
              ".xlsx": b"PK\x03\x04", ".docx": b"PK\x03\x04", ".pptx": b"PK\x03\x04"}


def refuse(name, reason):
    abort(400, description=f"{name}: {reason}")


def allowed_path(name):
    path = PurePosixPath(name)
    return not (not name or len(name) > 200 or not name.isprintable() or "\\" in name or path.is_absolute() or len(path.parts) > 4
                or any(part in ("", ".", "..") or part.startswith(".") for part in name.split("/")))


def supported(name):
    """Whether a file with this name could be accepted, before reading it."""
    path = PurePosixPath(name)
    return allowed_path(name) and path.name.casefold() != "skill.md" and path.suffix.lower() in TEXT | BINARY


def checked(name, data):
    path = PurePosixPath(name)
    if not allowed_path(name):
        refuse(name[:200], tr("Use a relative path without hidden files, at most four levels deep."))
    if path.name.casefold() == "skill.md":
        refuse(name, tr("Enter the instructions in the form. Attach only supporting files."))
    suffix = path.suffix.lower()
    if suffix in TEXT:
        try:
            if b"\0" in data:
                raise UnicodeError
            data.decode("utf-8")
        except UnicodeError:
            refuse(name, tr("This text file is not valid UTF-8."))
    elif suffix not in BINARY or not data.startswith(SIGNATURES[suffix]):
        refuse(name, tr("This file type is not supported."))
    return {"path": name, "size": len(data), "content": base64.b64encode(data).decode()}


def unpack(name, data):
    """Read a ZIP file without trusting its declared sizes."""
    try:
        with zipfile.ZipFile(BytesIO(data)) as archive:
            entries = [item for item in archive.infolist() if not item.is_dir() and not item.filename.startswith("__MACOSX/")]
            if len(entries) > MAX_FILES:
                refuse(name, tr("Attach at most {count} files.").format(count=MAX_FILES))
            total = 0
            result = []
            for item in entries:
                if item.flag_bits & 1:
                    refuse(name, tr("Encrypted ZIP files are not supported."))
                with archive.open(item) as source:
                    content = source.read(MAX_BYTES - total + 1)
                total += len(content)
                if total > MAX_BYTES:
                    refuse(name, tr("The files are larger than 1 MiB in total."))
                result.append((item.filename, content))
    except (zipfile.BadZipFile, OSError, RuntimeError, NotImplementedError, EOFError, ValueError):
        refuse(name, tr("The ZIP file cannot be read."))
    roots = {path.split("/")[0] for path, _ in result if "/" in path}
    if len(roots) == 1 and all("/" in path for path, _ in result):
        result = [(path.split("/", 1)[1], content) for path, content in result]
    return result


def from_uploads(c, uploads, previous=None, remove=(), base=()):
    """Return the digest for the kept and uploaded files, or None without files."""
    files = {item["path"]: item for item in [*contents(c, previous), *base] if item["path"] not in remove}
    for upload in uploads:
        if not upload.filename:
            continue
        data = upload.stream.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            refuse(upload.filename, tr("The files are larger than 1 MiB in total."))
        entries = unpack(upload.filename, data) if upload.filename.lower().endswith(".zip") else [(upload.filename, data)]
        for name, content in entries:
            files[name] = checked(name, content)
    if not files:
        return None
    check_set(files.values())
    return save_bundle(c, [files[path] for path in sorted(files)])


def check_set(items):
    paths = [item["path"] for item in items]
    if len(paths) > MAX_FILES:
        abort(400, description=tr("Attach at most {count} files.").format(count=MAX_FILES))
    if sum(item["size"] for item in items) > MAX_BYTES:
        abort(400, description=tr("The files are larger than 1 MiB in total."))
    if len({path.casefold() for path in paths}) != len(paths) or any(
            other.startswith(path + "/") for path in paths for other in paths):
        abort(400, description=tr("Two files have the same path."))


def remove_unused(c, digest):
    """Delete a set of files once no skill, sample, comparison or waiting run needs it."""
    if not digest or c.execute("""SELECT 1 FROM analysis_run WHERE status IN ('queued','running')
            AND tool_settings->'skill_snapshot' @> %s LIMIT 1""", (Jsonb([{"bundle": digest}]),)).fetchone():
        return
    try:
        with c.transaction():
            c.execute("DELETE FROM skill_bundle WHERE digest=%s", (digest,))
    except ForeignKeyViolation:
        pass


def save_bundle(c, ordered):
    digest = hashlib.sha256(json.dumps(ordered, sort_keys=True).encode()).hexdigest()
    c.execute("INSERT INTO skill_bundle VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
              (digest, Jsonb(ordered), sum(item["size"] for item in ordered)))
    return digest


def contents(c, digest):
    if not digest:
        return []
    return c.execute("SELECT files FROM skill_bundle WHERE digest=%s", (digest,)).fetchone()["files"]


def text_of(item):
    if PurePosixPath(item["path"]).suffix.lower() in TEXT:
        return base64.b64decode(item["content"]).decode()


def listing(c, digest):
    """File names, sizes and readable text for a review page."""
    return [{"path": item["path"], "size": item["size"], "digest": digest, "text": text_of(item)} for item in contents(c, digest)]


def difference(c, before, after):
    """Compare two skill versions, including their files."""
    lines = []

    def add(name, old, new):
        if old != new:
            lines.extend(unified_diff((old or "").splitlines(), (new or "").splitlines(), name, name, lineterm="", n=2))
    for key in ("title", "description", "body"):
        add(key, before[key], after[key])
    old, new = ({item["path"]: item for item in contents(c, skill["bundle"])} for skill in (before, after))
    for path in sorted({*old, *new}):
        first, second = old.get(path), new.get(path)
        if first == second:
            continue
        sides = [text_of(item) if item else "" for item in (first, second)]
        if None in sides:
            lines.append(f"{path}: {first['size'] if first else 0} → {second['size'] if second else 0} bytes")
        else:
            add(path, *sides)
    return "\n".join(lines)


def init_app(app):
    @app.get("/settings/skills/files/<digest>/<path:path>")
    def skill_file(digest, path):
        with db() as c:
            if not c.execute("""SELECT 1 FROM personal_skill WHERE owner_id=%s AND bundle=%s
                    UNION ALL SELECT 1 FROM skill_release WHERE bundle=%s AND (state IN ('approved','closed') AND version IS NOT NULL OR author=%s OR %s) LIMIT 1""",
                    (g.owner, digest, digest, g.owner, g.is_admin)).fetchone():
                abort(404)
            item = next((item for item in contents(c, digest) if item["path"] == path), None)
        if not item:
            abort(404)
        response = make_response(base64.b64decode(item["content"]))
        response.headers["Content-Type"] = "application/octet-stream"
        response.headers.set("Content-Disposition", "attachment", filename=PurePosixPath(path).name)
        return response

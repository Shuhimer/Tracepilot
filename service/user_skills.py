"""Validate personal Markdown skills and read the account registry."""
from pathlib import Path
import re

from .i18n import tr


NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
INVOCATION = re.compile(r"^/skill:([a-z0-9]+(?:-[a-z0-9]+)*)(?:\s|$)", re.ASCII)
MAX_BODY_BYTES = 65536


def valid_name(name):
    return isinstance(name, str) and len(name) <= 64 and NAME.fullmatch(name) is not None


def validated_skill(value):
    if not isinstance(value, dict):
        return None
    name, description, body = (value.get(key) for key in ("name", "description", "body"))
    if not valid_name(name) or not isinstance(description, str) or not isinstance(body, str):
        return None
    description = description.strip()
    if not 0 < len(description) <= 200 or len(description.splitlines()) != 1 or "\x00" in description:
        return None
    if not body.strip() or "\x00" in body or body.lstrip().splitlines()[0].rstrip() == "---":
        return None
    try:
        description.encode("utf-8")
        if len(body.encode("utf-8")) > MAX_BODY_BYTES:
            return None
    except UnicodeError:
        return None
    return {"name":name,"description":description,"body":body}


def entries(c, owner):
    rows = c.execute('SELECT * FROM account_skills(%s) ORDER BY name COLLATE "C"', (owner,)).fetchall()
    for row in rows:
        if row["builtin"]:
            row["description"] = tr(row["description"])
            path = Path(__file__).with_name("skills") / row["name"] / "SKILL.md"
            row["body"] = path.read_text(encoding="utf-8").split("---", 2)[2].lstrip("\n")
    return rows


def enabled_labels(c, owner):
    rows = c.execute('SELECT name,description,builtin FROM account_skills(%s) WHERE enabled ORDER BY name COLLATE "C"', (owner,))
    return {row["name"]: tr(row["description"]) if row["builtin"] else row["description"] for row in rows}

"""Validate personal Markdown skills and read the account registry."""
from difflib import unified_diff
import hashlib
from pathlib import Path
import re

from .i18n import tr


NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
INVOCATION = re.compile(r"^/skill:([a-z0-9]+(?:-[a-z0-9]+)*)(?:\s|$)", re.ASCII)
MAX_BODY_BYTES = 65536
# Source text for translations; the database keeps the same English description.
BUILTIN_DESCRIPTIONS = {
    "skill-creator": "Draft a reusable Markdown skill from the current conversation or analysis workflow.",
}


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


def revision(skill):
    parts = (skill["description"], skill["body"], skill.get("title") or "", skill.get("bundle") or "")
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()


def display_title(value):
    """An optional name in the user's own language, shown beside the command name."""
    value = (value or "").strip()
    return value if len(value) <= 60 and value.isprintable() else None


def compare_drafts(c, runs, owner):
    """Show how a drafted revision differs from the reader's saved skill."""
    drafts = {}
    for run in runs:
        draft = (run["interaction"] or {}).get("skill_draft")
        if draft:
            drafts.setdefault(draft["name"], []).append((run, draft))
    if not drafts:
        return
    for saved in c.execute("""SELECT name,title,description,body,bundle FROM personal_skill
            WHERE owner_id=%s AND name=ANY(%s)""", (owner, list(drafts))).fetchall():
        for run, draft in drafts[saved["name"]]:
            before, after = ([item["description"], "", *item["body"].splitlines()] for item in (saved, draft))
            run["skill_revision"] = {"digest": revision(saved),
                                     "diff": "\n".join(list(unified_diff(before, after, lineterm="", n=2))[2:])}


def entries(c, owner):
    rows = c.execute('SELECT * FROM account_skills(%s) ORDER BY name COLLATE "C"', (owner,)).fetchall()
    for row in rows:
        if row["builtin"]:
            row["description"] = tr(BUILTIN_DESCRIPTIONS.get(row["name"], row["description"]))
            path = Path(__file__).with_name("skills") / row["name"] / "SKILL.md"
            row["body"] = path.read_text(encoding="utf-8").split("---", 2)[2].lstrip("\n")
    return rows


def enabled_labels(c, owner, storage=None):
    labels = {}
    for row in c.execute('SELECT * FROM account_skills(%s,%s) WHERE enabled ORDER BY name COLLATE "C"', (owner, storage)):
        text = tr(row["description"]) if row["builtin"] else row["description"]
        if row["title"]:
            text = row["title"] + " · " + text
        if row["project"]:
            text += " · " + tr("Project version {version}").format(version=row["version"])
        labels[row["name"]] = text
    return labels

"""Validate or atomically replace the organization quota snapshot."""

import argparse
import json
from pathlib import Path
import sys

import psycopg

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service.db import db
from service.site_identity import valid_id


LIMITS = {"monthly_runs": 2**63 - 1, "monthly_tokens": 2**63 - 1, "max_running": 2**31 - 1}


def unique_keys(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate JSON field")
    return fields


def identifier(value):
    if not valid_id(value) or len(value.encode()) > 512:
        raise ValueError("Expected a valid identity ID of at most 512 UTF-8 bytes")
    return value


def read_snapshot(path):
    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_keys)
    if not isinstance(data, dict) or data.keys() != {"organizations"} or not isinstance(data["organizations"], list):
        raise ValueError("Expected an object containing only an organizations array")
    policies, members = {}, {}
    for item in data["organizations"]:
        if not isinstance(item, dict) or item.keys() - {"id", "members"} - LIMITS.keys():
            raise ValueError("Invalid organization or unexpected field")
        group = identifier(item.get("id"))
        if group in policies:
            raise ValueError("Duplicate organization")
        if not isinstance(item.get("members"), list) or not item["members"]:
            raise ValueError("Each organization requires at least one member")
        for member in item["members"]:
            owner = identifier(member)
            if owner in members:
                raise ValueError("Each account must appear only once in the snapshot")
            members[owner] = group
        for key, maximum in LIMITS.items():
            value = item.get(key)
            if value is not None and (type(value) is not int or not 0 <= value <= maximum):
                raise ValueError(f"{key} must be null or an integer from 0 to {maximum}")
        limits = tuple(item.get(key) for key in LIMITS)
        if all(value is None for value in limits):
            raise ValueError("Each organization requires at least one limit")
        policies[group] = limits
    return policies, members


def replace(policies, members):
    with db() as connection, connection.cursor() as cursor:
        # Same transaction lock as claim_analysis() and the administrator's quota editor.
        cursor.execute("SELECT pg_advisory_xact_lock(51983423)")
        cursor.execute("DELETE FROM organization_member")
        cursor.execute("DELETE FROM organization_quota")
        cursor.executemany("""INSERT INTO organization_quota(id,monthly_runs,monthly_tokens,max_running)
                              VALUES (%s,%s,%s,%s)""", [(key, *limits) for key, limits in policies.items()])
        cursor.executemany("INSERT INTO organization_member(owner_id,organization_id) VALUES (%s,%s)",
                           list(members.items()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--apply", action="store_true", help="replace all organization quotas in DATABASE_URL")
    args = parser.parse_args()
    try:
        policies, members = read_snapshot(args.snapshot)
    except (ValueError, OSError, RecursionError) as exc:
        parser.error(str(exc))
    if args.apply:
        try:
            replace(policies, members)
        except (KeyError, psycopg.Error):
            parser.error("Could not apply the snapshot. Check DATABASE_URL and migration 044.")
    action = "Applied" if args.apply else "Validated only"
    print(f"{action} · {len(policies)} organizations · {len(members)} members")


if __name__ == "__main__":
    main()

"""Validate or atomically replace the organization quota snapshot."""

import argparse
import json
from pathlib import Path
import sys
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import psycopg
from psycopg.types.json import Jsonb

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service.db import db
from service.site_identity import load_provider, valid_id


RESOURCES = {"models", "servers", "agents", "packages", "profiles"}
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


def validate_snapshot(data):
    if not isinstance(data, dict) or data.keys() != {"organizations"} or not isinstance(data["organizations"], list):
        raise ValueError("Expected an object containing only an organizations array")
    policies, members = {}, {}
    for item in data["organizations"]:
        if not isinstance(item, dict) or item.keys() - {"id", "members", "allowed", "monthly_zone"} - LIMITS.keys():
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
        allowed = item.get("allowed", {})
        if not isinstance(allowed, dict) or allowed.keys() - RESOURCES:
            raise ValueError("Invalid resource policy")
        for ids in allowed.values():
            if not isinstance(ids, list) or len({identifier(value) for value in ids}) != len(ids):
                raise ValueError("Expected a list of unique resource IDs")
        if not allowed and all(value is None for value in limits):
            raise ValueError("Each organization requires at least one limit or resource policy")
        zone = item.get("monthly_zone", "UTC")
        if not isinstance(zone, str) or (zone != "UTC" and "/" not in zone):
            raise ValueError("Expected an IANA time zone such as Asia/Seoul")
        try:
            ZoneInfo(zone)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("Unknown organization time zone") from None
        policies[group] = (*limits, Jsonb(allowed), zone)
    return policies, members


def replace(policies, members):
    with db() as connection, connection.cursor() as cursor:
        # Same transaction lock as claim_analysis() and the administrator's quota editor.
        cursor.execute("SELECT pg_advisory_xact_lock(51983423)")
        cursor.execute("SELECT name FROM pg_timezone_names WHERE name=ANY(%s)",
                       (list({limits[-1] for limits in policies.values()}),))
        available = {row["name"] for row in cursor.fetchall()}
        if any(limits[-1] not in available for limits in policies.values()):
            raise ValueError("The database does not support this time zone")
        cursor.execute("DELETE FROM organization_member")
        cursor.execute("DELETE FROM organization_quota")
        cursor.executemany("""INSERT INTO organization_quota(id,monthly_runs,monthly_tokens,max_running,allowed,monthly_zone)
                              VALUES (%s,%s,%s,%s,%s,%s)""", [(key, *limits) for key, limits in policies.items()])
        cursor.executemany("INSERT INTO organization_member(owner_id,organization_id) VALUES (%s,%s)",
                           list(members.items()))
        cursor.execute("""UPDATE analysis_run r SET status='failed',
                            failure_reason='This organization does not allow the selected model, tools or runtime.'
            FROM analysis_session a WHERE a.id=r.session_id AND r.status='queued' AND NOT r.inherited
                AND NOT organization_permits(a.owner_id,r.tool_settings,r.runtime_profile_snapshot)""")
        return cursor.rowcount


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path, nargs="?")
    parser.add_argument("--provider", help="trusted module:factory exposing snapshot()")
    parser.add_argument("--accept-empty", action="store_true",
                        help="permit an empty directory snapshot to remove all organization policies")
    parser.add_argument("--apply", action="store_true", help="replace all organization quotas in DATABASE_URL")
    args = parser.parse_args()
    if bool(args.snapshot) == bool(args.provider):
        parser.error("Supply exactly one snapshot file or --provider")
    if args.provider:
        try:
            data = load_provider(args.provider, "--provider", ("snapshot",)).snapshot()
        except Exception:
            parser.error("Directory snapshot failed. Check the configured provider.")
        if data == {"organizations": []} and not args.accept_empty:
            parser.error("Empty directory snapshot. Use --accept-empty to clear policies.")
    try:
        if args.snapshot:
            data = json.loads(args.snapshot.read_text(encoding="utf-8"), object_pairs_hook=unique_keys)
        policies, members = validate_snapshot(data)
    except (ValueError, OSError, RecursionError) as exc:
        parser.error(str(exc))
    if args.apply:
        try:
            closed = replace(policies, members)
        except (ValueError, KeyError, psycopg.Error):
            parser.error("Could not apply the snapshot. Check DATABASE_URL and migration 051 and time zones.")
        print(f"Disallowed queued runs closed: {closed}")
    action = "Applied" if args.apply else "Validated only"
    print(f"{action} · {len(policies)} organizations · {len(members)} members")


if __name__ == "__main__":
    main()

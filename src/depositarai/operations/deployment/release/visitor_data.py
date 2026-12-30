"""Keep retention settings in the release journal."""

import argparse
import json
import os
import re
import sys
from datetime import date, datetime, timezone

from depositarai.environment import trace_ttl_seconds
from depositarai.limits import DEFAULT_TRACE_TTL
from depositarai.serialization import strict_json
from depositarai.website_backend.visitor_data import (
    RecordSettings,
    read_features,
    read_services,
)

from .commands import get


def _snapshot(namespace: str):
    web = strict_json(get(namespace, "deployment", "web", output="json"))
    [container] = web["spec"]["template"]["spec"]["containers"]
    env = {item["name"]: item["value"] for item in container["env"]}
    commit = env["SOURCE_REVISION"]
    if not re.fullmatch("[0-9a-f]{40}", commit):
        raise ValueError
    settings = RecordSettings.from_environment(env)
    data = None
    if settings.monitoring:
        data = get(namespace, "configmap", "monitoring-records", output="json")
    raw = strict_json(data)["data"]["records.json"].encode() if data else b""
    return dict(
        commit=commit,
        records=settings.public(raw),
        retention_days=trace_ttl_seconds(env, DEFAULT_TRACE_TTL) / 86400,
        **read_features(env),
        **read_services(env),
    )


def record(namespace: str):
    try:
        facts = _snapshot(namespace)
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        facts = {"unknown": True}
    entry = dict(
        facts, namespace=namespace, at=datetime.now(timezone.utc).isoformat()
    )
    print(json.dumps({"visitor_data": entry}), flush=True)
    return int("unknown" in facts)


def _history(day: date, namespace: str):
    """Return the lines of the day after the last one from before it."""
    rows = []
    for line in sys.stdin:
        row = strict_json(line.encode())["visitor_data"]
        written = datetime.fromisoformat(row["at"]).date()
        # Before December 2026, a line didn't name its site.
        if row.get("namespace", namespace) != namespace or written > day:
            continue
        if written < day:
            rows = []
        rows.append(row)
    return rows


def show(day: date, namespace: str):
    """Print what was in force, and say what the lines leave open."""
    try:
        rows = _history(day, namespace)
    except (ValueError, KeyError, TypeError, RecursionError):
        rows = []
    for row in rows:
        print(json.dumps(row))
    problems = []
    if not rows or any("commit" not in row for row in rows):
        problems.append("Missing or unreadable history")
    if any("namespace" not in row for row in rows):
        problems.append(
            "An older version wrote a line without a namespace. If this "
            "machine has several sites, compare its commit with your notes."
        )
    for problem in problems:
        print(problem, file=sys.stderr)
    return int(bool(problems))


def main():
    parser = argparse.ArgumentParser(
        epilog="Set SITE_NAMESPACE to see the settings of a day."
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("day", nargs="?", type=date.fromisoformat)
    group.add_argument(
        "--record",
        metavar="NAMESPACE",
        help="print current visitor data settings for this namespace",
    )
    args = parser.parse_args()
    if args.record:
        return record(args.record)
    namespace = os.environ.get("SITE_NAMESPACE")
    if not namespace:
        parser.exit(1, "Export SITE_NAMESPACE first.\n")
    return show(args.day, namespace)

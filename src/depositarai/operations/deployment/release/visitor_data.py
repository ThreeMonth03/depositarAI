"""Keep retention settings in the release journal."""

import argparse
import json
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
    entry = dict(facts, at=datetime.now(timezone.utc).isoformat())
    print(json.dumps({"visitor_data": entry}), flush=True)
    return int("unknown" in facts)


def main():
    parser = argparse.ArgumentParser()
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
    rows = []
    try:
        for line in sys.stdin:
            row = strict_json(line.encode())["visitor_data"]
            day = datetime.fromisoformat(row["at"]).date()
            if day < args.day:
                rows = [row]
            elif day == args.day:
                rows.append(row)
    except (ValueError, KeyError, TypeError, RecursionError):
        rows = []
    for row in rows:
        print(json.dumps(row))
    if not rows or any("commit" not in row for row in rows):
        print("Missing or unreadable history", file=sys.stderr)
        return 1
    return 0

"""Keep retention settings in the release journal."""

import argparse
import json
import os
import re
import sys
from datetime import date, datetime, timezone
from operator import itemgetter

from depositarai.environment import trace_ttl_seconds
from depositarai.limits import DEFAULT_TRACE_TTL
from depositarai.serialization import strict_json
from depositarai.website_backend.visitor_data import (
    RecordSettings,
    read_features,
    read_services,
)

from .commands import get

UNREADABLE = (
    ValueError,
    KeyError,
    TypeError,
    AttributeError,
    RecursionError,
)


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
    except UNREADABLE:
        facts = {"unknown": True}
    entry = dict(
        facts, namespace=namespace, at=datetime.now(timezone.utc).isoformat()
    )
    print(json.dumps({"visitor_data": entry}), flush=True)
    return int("unknown" in facts)


def _history(day: date, namespace: str):
    """Return the lines of the day after the last one from before it."""
    lines = []
    for line in sys.stdin:
        row = strict_json(line.encode())["visitor_data"]
        site = row.get("namespace")
        # Before December 2026, a line didn't name its site.
        if site and isinstance(site, str) and site != namespace:
            continue
        at = datetime.fromisoformat(row["at"])
        if at.tzinfo is None:
            raise ValueError
        lines.append((at.astimezone(timezone.utc), row))
    # Somebody can have put a file together from several copies.
    lines.sort(key=itemgetter(0))
    rows, before = [], False
    for at, row in lines:
        if at.date() < day:
            rows, before = [], True
        if at.date() <= day:
            rows.append(row)
    return rows, before


def show(day: date, namespace: str):
    """Print what was in force, and say what the lines leave open."""
    try:
        rows, before = _history(day, namespace)
    except (*UNREADABLE, OverflowError):
        rows, before = [], False
    for row in rows:
        print(json.dumps(row))
    problems = []
    if not rows or not all(row.get("commit") for row in rows):
        problems.append("Missing or unreadable history")
    elif not before:
        problems.append(
            "No line is from before this day. Look at your notes for what "
            "was in force until the first one."
        )
    if any(row.get("namespace") != namespace for row in rows):
        problems.append(
            "A line doesn't name its site. If this machine has several sites, "
            "compare its commit with your notes."
        )
    for problem in problems:
        print(problem, file=sys.stderr)
    return int(bool(problems))


def main():
    parser = argparse.ArgumentParser(
        usage="%(prog)s [-h] (--record NAMESPACE | day)",
        description=(
            "Print the settings for visitor data, either of now or of a day."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Keep the line of --record, for example in the journal:\n\n"
            "%(prog)s --record library |\n"
            "  systemd-cat -t depositarai-visitor-data\n\n"
            "A day needs the kept lines on stdin, and SITE_NAMESPACE:\n\n"
            "%(prog)s 2027-01-20 < kept-lines.jsonl\n\n"
            "docs/guide/operations/visitor-data.md shows how to read them\n"
            "from the journal."
        ),
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "day",
        nargs="?",
        type=date.fromisoformat,
        help="day in UTC, such as 2027-01-20",
    )
    group.add_argument(
        "--record",
        metavar="NAMESPACE",
        help="print the settings of now in one line, and save them nowhere",
    )
    args = parser.parse_args()
    if args.record:
        return record(args.record)
    namespace = os.environ.get("SITE_NAMESPACE")
    if not namespace:
        parser.exit(1, "Export SITE_NAMESPACE first.\n")
    return show(args.day, namespace)

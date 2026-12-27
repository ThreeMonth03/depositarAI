"""Find one request in JSON logs on stdin or in the site’s Pods."""

import argparse
import json
import re
import sys
from collections.abc import Iterable, Iterator, Sequence

from depositarai.serialization import strict_json

from .refresh import record
from .release import commands

_ID = re.compile("[0-9a-f]{32}")
_FIELDS = (
    "event",
    "job",
    "route",
    "status",
    "http_status",
    "stage",
    "reason",
    "cause",
    "kind",
    "step",
    "fallback",
    "input_kind",
    "scope_verdict",
    "second_opinion",
    "plan_action",
    "rule",
)
_CODE = re.compile(r"[a-z0-9_.-]{1,64}")


def _measurements(values: object):
    if not isinstance(values, dict):
        return {}
    return {
        key: value
        for key, value in values.items()
        if _CODE.fullmatch(key)
        and type(value) in (int, float)
        and 0 <= value <= 10**9
    }


def _model_calls(values: object):
    if not isinstance(values, dict):
        return {}
    return {
        role: metrics
        for role, calls in values.items()
        if _CODE.fullmatch(role) and (metrics := _measurements(calls))
    }


def _summary(row: dict):
    # Never copy a whole record. Search events may have raw text and
    # access records may contain an address or a browser fingerprint.
    result = {
        field: row[field]
        for field in ("has_search", "scope_override")
        if type(row.get(field)) is bool
    }
    for field in _FIELDS:
        value = row.get(field)
        if isinstance(value, str):
            result[field] = value if _CODE.fullmatch(value) else "omitted"
        elif type(value) is int and 100 <= value <= 599:
            result[field] = value
    upstream = row.get("upstream_request_id")
    if isinstance(upstream, str) and _ID.fullmatch(upstream):
        result["upstream_request_id"] = upstream
    result.update(_measurements({"duration_ms": row.get("duration_ms")}))
    if timing := _measurements(row.get("timing_ms")):
        result["timing_ms"] = timing
    if models := _model_calls(row.get("model_calls")):
        result["model_calls"] = models
    if row.get("source") in ("api", "bff"):
        result["source"] = row["source"]
    return result


def _pod_lines(lines: Iterable[bytes]):
    """Join partial records from each stream in one Pod log file."""
    pending: dict[bytes, bytearray] = {}
    for line in lines:
        match = re.match(rb"^\S+ (stdout|stderr) ([PF]) ", line)
        if not match:
            yield line
            continue
        stream, flag = match.groups()
        parts = pending.setdefault(stream, bytearray())
        parts.extend(line[match.end() :].removesuffix(b"\n"))
        if flag == b"F":
            yield bytes(pending.pop(stream))


def _events(lines: Iterable[tuple[str, bytes]]):
    for job, line in lines:
        try:
            row = strict_json(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(row, dict):
            continue
        key = row.get("request_id")
        if isinstance(key, str) and _ID.fullmatch(key):
            yield key, job, row


def _read(prefix: str, lines: Iterable[tuple[str, bytes]]):
    found = None
    events = []
    for key, job, row in _events(lines):
        if not key.startswith(prefix):
            continue
        if found is not None and found != key:
            return {"status": "ambiguous"}
        found = key
        event = _summary(row)
        if job:
            event["job"] = job
        events.append(event)
    if found is None:
        return {"status": "unknown"}
    return {"request_id": found, "events": events}


_PARTS = (
    ("office-origin", "office-origin"),
    ("public-edge", "public-edge"),
    ("public-edge", "antibot"),
    ("public-edge", "public-entry"),
    ("web-nginx", "web-nginx"),
    ("web", "web"),
    (record.API, record.API),
)


def _pods(scope: Sequence[str]):
    from . import site

    service = site._read("kubectl", scope, "get", "service", record.API)
    selector = service["spec"]["selector"]
    if selector.get("app.kubernetes.io/component") != record.API:
        raise ValueError
    pods, routed = site.site_pods(scope, selector)
    groups: dict[str, list[str]] = {}
    for pod in pods:
        meta = pod["metadata"]
        component = meta["labels"].get("app.kubernetes.io/component")
        if component != record.API or pod in routed:
            groups.setdefault(component, []).append(site._name(meta["name"]))
    return groups


def _logs(
    scope: Sequence[str], since: str, missed: list[str]
) -> Iterator[tuple[str, bytes]]:
    from . import site

    try:
        groups = _pods(scope)
    except site.ERRORS:
        missed.append("all Pod logs (check the API Service and Pod list)")
        return
    for component, container in _PARTS:
        names = groups.get(component, [])
        if not names:
            missed.append(container)
        for name in names:
            try:
                data = commands._run(
                    "kubectl",
                    scope,
                    "logs",
                    (f"pod/{name}", "-c", container, f"--since-time={since}"),
                    timeout=20,
                    log_stderr=False,
                )
            except commands.ReleaseError:
                missed.append(f"{name}/{container}")
                continue
            for line in data.splitlines():
                yield container, line


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--namespace", help="site namespace for kubectl")
    parser.add_argument("--since-time", help="start time in UTC for Pod logs")
    parser.add_argument("id", metavar="ID")
    args = parser.parse_args()
    if not re.fullmatch("[0-9a-f]{12}(?:[0-9a-f]{20})?", args.id):
        parser.error("expected 12 or 32 lowercase hexadecimal digits")
    if (args.namespace is None) != (args.since_time is None):
        parser.error("use --namespace and --since-time together")
    missed: list[str] = []
    if args.namespace is not None:
        from . import site

        try:
            namespace = site._name(args.namespace)
        except ValueError:
            parser.error("expected a Kubernetes namespace")
        lines = _logs(("--namespace", namespace), args.since_time, missed)
    else:
        lines = (("", line) for line in _pod_lines(sys.stdin.buffer))
    report = _read(args.id, lines)
    print(json.dumps(report))
    if missed:
        print("Skipped: " + ", ".join(missed), file=sys.stderr)
        return 1
    return 0 if "events" in report else 2

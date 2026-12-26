"""Project one request from supplied JSON logs without printing its words."""

import argparse
import json
import re
import sys

from depositarai.serialization import strict_json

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
    result = {}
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


def _read(prefix: str):
    found = None
    events = []
    for line in sys.stdin.buffer:
        try:
            row = strict_json(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(row, dict):
            continue
        key = row.get("request_id")
        if not isinstance(key, str) or not _ID.fullmatch(key):
            continue
        if not key.startswith(prefix):
            continue
        if found is not None and found != key:
            return {"status": "ambiguous"}
        found = key
        events.append(_summary(row))
    if found is None:
        return {"status": "unknown"}
    return {"request_id": found, "events": events}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("id", metavar="ID")
    args = parser.parse_args()
    if not re.fullmatch("[0-9a-f]{12}(?:[0-9a-f]{20})?", args.id):
        parser.error("expected 12 or 32 lowercase hexadecimal digits")
    report = _read(args.id)
    print(json.dumps(report))
    return 0 if "events" in report else 2

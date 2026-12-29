"""Turn Helm errors into instructions without quoting their input."""

from __future__ import annotations

import re
import sys
from collections.abc import Iterator, Mapping
from itertools import takewhile
from typing import Any

from depositarai.operations.shared.paths import repository_root
from depositarai.serialization import strict_json

CHART = repository_root() / "deploy/k3s/chart"
GET_HELM = (
    "Get Helm with bash scripts/operations/k3s-release-tools.sh TOOLS_DIR."
)


def _names(schema: Any) -> Iterator[str]:
    if isinstance(schema, dict):
        yield from schema.get("properties", {})
        for child in schema.values():
            yield from _names(child)
    elif isinstance(schema, list):
        for child in schema:
            yield from _names(child)


def place(path: str, locations: Mapping[str, str]) -> str:
    """Name the file and the line of a setting, if it stands in a file."""
    return f" ({locations[path]})" if path in locations else ""


def _setting(path: str, reason: str, locations: Mapping[str, str]) -> str:
    setting = path.removesuffix(": ")
    if "additional properties" in reason:
        # Only a simple key, never a pointer, URL or a pasted token.
        key = re.fullmatch(
            r"additional properties '([a-z][a-zA-Z0-9_-]{0,63})' not allowed",
            reason,
        )
        name = f" {key[1]}" if key else ""
        full = f"{setting}{name.replace(' ', '.')}".removeprefix(".")
        line = place(full, locations) if key else ""
        return f"{path}Unknown setting{name}{line}. Check the name."
    if path.endswith("keySecret: "):
        return (
            f"{path}use the Kubernetes Secret name. "
            "Put the key in its key entry."
        )
    if path.startswith("site.fields."):
        return (
            f"{path}use one to five names separated by dots, without spaces."
        )
    if path == "site.filter: ":
        return f"{path}use one part such as organization:parks."
    if path.endswith("address: "):
        return f"{path}use a URL without credentials or a query."
    if reason.startswith("missing propert"):
        # The names come from our schema, not from the settings.
        missing = ", ".join(re.findall(r"'(\w+)'", reason))
        return f"{path}set {missing} too."
    if "want boolean" in reason:
        return f"{path}use true or false."
    return _wrong_value(path, reason, place(setting, locations))


def _wrong_value(path: str, reason: str, line: str) -> str:
    if reason.startswith("value must be one of "):
        # These come from our schema, not from the settings.
        named = re.findall(r"'([\w-]+)'", reason)
        values = " or ".join(f"`{value}`" for value in named)
        empty = ", or leave it empty" if "''" in reason else ""
        return f"{path}use {values}{empty}{line}."
    advice = "Check its value."
    if path.endswith(
        ("memory: ", ".index: ", ".sessions: ", ".visitorCounters: ")
    ):
        advice = "Use whole Mi or Gi, such as 512Mi."
    elif path.endswith("cpu: "):
        advice = 'Use whole cores such as "1", or thousandths such as 250m.'
    return f"{path}invalid setting{line}. {advice}"


def _schema_error(
    pointer: str, reason: str, names: set[str], locations: Mapping[str, str]
) -> str:
    # Below a list or a table of the site's own names, name only that.
    parts = takewhile(names.__contains__, pointer.split("/")[1:])
    path = ".".join(parts)
    return _setting(f"{path}: " if path else "", reason, locations)


def _chart_fault(detail: str) -> str | None:
    # Helm also reports execution errors for its own functions. Trust only
    # explicit fail/required calls in our chart, never the rest of stderr.
    match = re.search(
        r"^Error: (?:(?:UPGRADE|INSTALLATION|ROLLBACK) FAILED: )?"
        r"execution error at \(depositarai/templates/"
        r"([\w.-]+):(\d+):\d+\): (.+?)(?:\n\n|\Z)",
        detail.strip(),
        re.DOTALL | re.MULTILINE,
    )
    if not match:
        return None
    file, line, fault = match.groups()
    source = (CHART / "templates" / file).read_text().splitlines()
    number = int(line)
    if 0 < number <= len(source) and re.search(
        r"\b(fail|required)\b", source[number - 1]
    ):
        return fault
    return None


def _diagnostics(detail: str, locations: Mapping[str, str]) -> Iterator[str]:
    import yaml

    if fault := _chart_fault(detail):
        yield fault
        return
    schema = strict_json((CHART / "values.schema.json").read_bytes())
    names = set(_names(schema))
    names.update(yaml.safe_load((CHART / "workloads.yaml").read_bytes()))
    for line in detail.splitlines():
        match = re.search(r"\bat '(/[^']*)?': (.*)", line)
        if match:
            pointer, reason = match.groups()
            if reason != "'allOf' failed":
                yield _schema_error(pointer or "", reason, names, locations)


def explain(stderr: bytes, locations: Mapping[str, str] | None = None) -> str:
    """Use fixed advice for known settings and a safe fallback otherwise."""
    detail = stderr.decode(errors="replace")
    try:
        lines = dict.fromkeys(_diagnostics(detail, locations or {}))
    except (OSError, ValueError):
        lines = {}
    if lines:
        return "\n".join(lines)
    return helm_cause(detail) or "Helm rejected the settings. Check site.yaml."


def helm_cause(detail: str) -> str | None:
    """Name only the known cause of a Helm command failure."""
    for cause, advice in (
        ("certificate has expired", "certificate has expired"),
        ("x509:", "Check the Kubernetes certificate."),
        ("connection refused", "connection refused"),
        ("context deadline exceeded", "context deadline exceeded"),
        ("timed out", "timed out waiting"),
        # A Pod of a StatefulSet keeps crashing. Helm 4 doesn't wait longer.
        ("not ready. status: failed", "not ready. status: Failed"),
        ("you must be logged in", "You must be logged in to the server"),
        (
            "unknown flag",
            f"Helm doesn't know an option of this version. {GET_HELM}",
        ),
    ):
        if cause in detail.lower():
            return advice
    return None


if __name__ == "__main__":
    raw = sys.stdin.buffer.read()
    if sys.argv[1:] == ["--read-values"]:
        cause = helm_cause(raw.decode(errors="replace"))
        if cause:
            print(cause, file=sys.stderr)
        advice = "Helm can't read the installed values. Check the cluster."
        print(advice, file=sys.stderr)
    else:
        print(explain(raw), file=sys.stderr)

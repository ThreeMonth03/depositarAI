"""Turn Helm errors into instructions without quoting their input."""

import re
from collections.abc import Iterator
from typing import Any

from depositarai.operations.shared.paths import repository_root
from depositarai.serialization import strict_json

CHART = repository_root() / "deploy/k3s/chart"


def _names(schema: Any) -> Iterator[str]:
    if isinstance(schema, dict):
        yield from schema.get("properties", {})
        for child in schema.values():
            yield from _names(child)
    elif isinstance(schema, list):
        for child in schema:
            yield from _names(child)


def _setting(path: str, reason: str) -> str:
    if (
        reason.startswith("invalid propertyName")
        or "additional properties" in reason
    ):
        return f"{path}Unknown setting. Check the name."
    if reason.startswith("value must be one of 'per_night'"):
        return "Unknown file limit. Check refresh.files, e.g. per_night."
    if path.endswith("keySecret: "):
        return (
            f"{path}use the Kubernetes Secret name. "
            "Put the key in its key entry."
        )
    if path.endswith("address: "):
        return f"{path}use a URL without credentials or a query."
    if "want boolean" in reason:
        return f"{path}use true or false."
    return f"{path}invalid setting. Check its value."


def _schema_error(pointer: str, reason: str, names: set[str]) -> str:
    parts = pointer.split("/")[1:]
    path = ".".join(parts) + ": " if parts else ""
    return _setting(path if set(parts) <= names else "", reason)


def _diagnostics(detail: str) -> Iterator[str]:
    import yaml

    # Even a JSON pointer can contain an operator's key. Only names from
    # the chart may reach the terminal. Never copy Helm's reason or pattern.
    schema = strict_json((CHART / "values.schema.json").read_bytes())
    names = set(_names(schema))
    names.update(yaml.safe_load((CHART / "workloads.yaml").read_bytes()))
    for line in detail.splitlines():
        match = re.search(r"\bat '(/[^']*)?': (.*)", line)
        if match:
            pointer, reason = match.groups()
            if reason == "'allOf' failed":
                continue
            yield _schema_error(pointer or "", reason, names)
        elif "set operator.name and operator.email" in line:
            yield "Missing contact. Set operator.name and operator.email."
        elif request := re.search(
            r"\brequests\.(\w[\w-]*)\.(cpu|memory) is ", line
        ):
            name, resource = request.groups()
            if name in names:
                yield f"requests.{name}.{resource} is too high. Lower it."


def explain(stderr: bytes) -> str:
    """Use fixed advice for known settings and a safe fallback otherwise."""
    try:
        lines = dict.fromkeys(_diagnostics(stderr.decode(errors="replace")))
    except (OSError, ValueError):
        lines = {}
    return "\n".join(lines) or "Helm rejected the settings. Check site.yaml."

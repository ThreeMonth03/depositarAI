"""Check settings, and say which value is wrong without repeating text."""

import re
from collections.abc import Mapping
from contextlib import suppress
from typing import Any

# The provider of a service that the operator of the site runs.
OWN = "own"
# One line without control characters, and without a space at either end.
ONE_LINE = re.compile(
    r"[^\x00-\x20\x7f-\x9f]"
    r"(?:[^\x00-\x1f\x7f-\x9f]{0,118}[^\x00-\x20\x7f-\x9f])?"
)


def number(text: str) -> Any:
    """Return the number in a text, or the text for the check below."""
    if re.fullmatch(r"0|-?[1-9][0-9]{0,14}", text):
        return int(text)
    with suppress(ValueError):
        return float(text)
    return text


def number_fault(value: Any, low: int, high: int):
    """Say why this is no whole number in the limits, or return None."""
    if type(value) is int and low <= value <= high:
        return None
    # A text can be a secret that somebody put into the wrong variable.
    found = {int: value, str: "text"}.get(type(value), "another type")
    return f"expected a whole number from {low} to {high}, found {found}"


def read_switch(environment: Mapping[str, str], name: str, default: str = "0"):
    value = environment.get(name, default)
    if value not in {"0", "1"}:
        raise ValueError(f"{name}: expected 0 or 1")
    return value == "1"


def is_commit(text: str):
    """Tell a commit from "development", which a copy from source reports."""
    return re.fullmatch(r"[0-9a-f]{40}", text) is not None


def trace_ttl_seconds(environment: Mapping[str, str], default: int):
    """Read the retention set on the website for the release journal."""
    raw = environment.get("WEB_TRACE_TTL_SECONDS")
    value = number(raw) if raw is not None else default
    if fault := number_fault(value, 1, 1073741824):
        raise ValueError(f"ttl_seconds (WEB_TRACE_TTL_SECONDS): {fault}")
    return value

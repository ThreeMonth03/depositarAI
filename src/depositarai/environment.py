"""Check settings, and say which value is wrong without repeating text."""

import re
from contextlib import suppress
from typing import Any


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

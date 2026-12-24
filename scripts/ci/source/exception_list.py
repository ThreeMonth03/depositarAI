"""Read the reviewed exceptions of a scan.

A review holds for at most 30 days. Then the scans on main report the finding
again, and the red daily run opens an Issue.
"""

import os
import re
import sys
from datetime import UTC, date, datetime, timedelta

from depositarai.serialization import strict_json


def today():
    """Return today, or nothing in a pull request.

    A pull request isn't the reason that a review ends. For the exceptions
    that it changes, tests/ci/source/test_exceptions.py checks the date.
    """
    if os.environ.get("GITHUB_EVENT_NAME") in {None, "", "pull_request"}:
        return None
    return datetime.now(UTC).date()


def calendar_day(text):
    value = date.fromisoformat(text)
    if value.isoformat() != text:
        raise ValueError(f"{text} isn't a date like 2026-12-31.")
    return value


def review_expiry(name, group):
    """Return the day when the review of a group of exceptions ends."""
    if (
        not re.fullmatch(r"[A-Za-z0-9-]+", group.get("owner", ""))
        or not group.get("reason", "").strip()
    ):
        raise ValueError(f"{name} needs an owner and a reason.")
    expires = calendar_day(group["expires"])
    length = expires - calendar_day(group["reviewed"])
    if not timedelta(0) < length <= timedelta(30):
        raise ValueError(f"{name} needs a review and expiry within 30 days.")
    return expires


def read(path, keys):
    """Return each listed finding, and whether its review still holds.

    The last part of a key names a file or an image, and may be empty.
    """
    day = today()
    listed = {}
    for number, group in enumerate(strict_json(path.read_bytes()), 1):
        name = f"{path}: group {number}"
        expires = review_expiry(name, group)
        holds = day is None or day < expires
        if not holds:
            print(f"{name} expired on {expires}.", file=sys.stderr)
        for key in keys(group):
            if not all(isinstance(part, str) for part in key) or not all(
                part.strip() for part in key[:-1]
            ):
                raise ValueError(f"{name} needs an exact finding, not {key}.")
            if key in listed:
                raise ValueError(f"{name} repeats {key}.")
            listed[key] = holds
    return listed

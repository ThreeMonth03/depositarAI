"""Validate and store the operator's announcement for the search website."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import re
from typing import TypedDict
import unicodedata

from search.operations.shared import private_io
from search.serialization import strict_json


DIRECTORY = "site-notice"
MOUNT = Path("/site-notice")
FILENAME = "notice.json"
ALLOWANCE_KEY_FILE = "trace-allowance-key"
DELETION_CONTACT_FILE = "trace-deletion-contact"
MAX_BYTES = 1024
MAX_AHEAD = timedelta(days=30)
KINDS = ("scheduled", "degraded")
MARKUP = re.compile(r"<\s*(?:/?[a-zA-Z]|[!?])")
ERROR_CODES = {
    "site_notice_invalid_kind",
    "site_notice_invalid_text",
    "site_notice_invalid_time",
    "site_notice_invalid_window",
    "site_notice_storage_invalid",
}


class NoticeError(ValueError):
    """A fixed diagnostic safe for operator output."""


class SiteNotice(TypedDict):
    start: str
    end: str
    kind: str
    text: str


def _time(value: str) -> datetime:
    try:
        if type(value) is str and "T" in value:
            instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if instant.tzinfo is not None:
                return instant.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        pass
    raise NoticeError("site_notice_invalid_time")


def _text(value):
    if (
        type(value) is not str
        or not 1 <= len(value) <= 120
        or not value.strip()
        or MARKUP.search(value)
        or any(
            unicodedata.category(char) in {"Cc", "Cf", "Cs"} for char in value
        )
    ):
        raise NoticeError("site_notice_invalid_text")
    return value


def _validate(start, end, kind, text, now) -> tuple[SiteNotice, datetime]:
    if kind not in KINDS:
        raise NoticeError("site_notice_invalid_kind")
    start, end = _time(start), _time(end)
    if start >= end or end > now + MAX_AHEAD:
        raise NoticeError("site_notice_invalid_window")
    return (
        {
            "start": start.isoformat().replace("+00:00", "Z"),
            "end": end.isoformat().replace("+00:00", "Z"),
            "kind": kind,
            "text": _text(text),
        },
        end,
    )


def _read(directory: Path) -> SiteNotice | None:
    fd = private_io.open_directory(directory)
    try:
        raw = strict_json(
            private_io.read_file(fd, FILENAME, mode=0o600, max_bytes=MAX_BYTES)
        )
        if (
            type(raw) is not dict
            or raw.keys() != SiteNotice.__annotations__.keys()
        ):
            raise ValueError("invalid notice record")
        now = datetime.now(timezone.utc)
        notice, end = _validate(**raw, now=now)
        return notice if now < end else None
    finally:
        os.close(fd)


def public_notice(directory: Path) -> SiteNotice | None:
    """Return an unexpired announcement, including before its start time."""
    try:
        return _read(directory)
    except (OSError, ValueError, RecursionError):
        return None


def _change(directory, action, options):
    notice = None
    if action == "set":
        now = datetime.now(timezone.utc)
        notice, end = _validate(
            options.start, options.end, options.kind, options.text, now
        )
        if end <= now:
            raise NoticeError("site_notice_invalid_window")

    fd = private_io.open_directory(directory, create=action == "set")
    try:
        if notice is None:
            os.unlink(FILENAME, dir_fd=fd)
            os.fsync(fd)
        else:
            private_io.write_json(
                fd, FILENAME, notice, replace=True, max_bytes=MAX_BYTES
            )
    finally:
        os.close(fd)
    return notice


def command(state_root: Path, options):
    """Run set, clear, or show for one private product state root."""
    directory = state_root / DIRECTORY
    action = options.notice_action
    try:
        notice = (
            _read(directory)
            if action == "show"
            else _change(directory, action, options)
        )
    except FileNotFoundError:
        if action == "set":
            raise NoticeError("site_notice_storage_invalid") from None
        notice = None
    except NoticeError:
        raise
    except (OSError, ValueError, RecursionError):
        raise NoticeError("site_notice_storage_invalid") from None
    return {"schema_version": 1, "status": "ok", "notice": notice}

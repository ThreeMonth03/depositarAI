"""Which files the reader takes tonight, and in which order.

New files come first. Failed files get another try after some days, and files
with a doubtful result when a newer reader can find more in them.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta
from typing import Any, Protocol

from depositarai.catalog import resources
from depositarai.operations.documents import enrichment, extractor
from depositarai.operations.shared.digests import canonical_json_sha256

# A file that failed gets its next tries after so many days. Then it waits
# until its entry changes at the source.
NEXT_TRIES = (1, 7)
# The catalog binds each text to the exact image. Only a change in what
# the reader can recover should reopen old results, even across image builds.
READER_VERSION = 5
# Version 5 can find more in some CSV files and in files that took too long.
NEWEST = {"CSV": READER_VERSION, "PDF": 4}
NO_MORE_TRIES = len(NEXT_TRIES) + 1


def fingerprint(resource: Mapping[str, Any]):
    """Name this version of a file, or None if it can't be in the catalog."""
    identity = enrichment.carry_identity(resource)
    if (
        identity is None
        or not 0 < identity[0]["declared_size"] <= extractor.MAX_INPUT_BYTES
    ):
        return None
    return canonical_json_sha256(identity)


def _is_due(entry: Mapping[str, Any], today: date):
    if not entry:
        return True
    if entry["tries"] >= NO_MORE_TRIES:
        return False
    pause = timedelta(days=NEXT_TRIES[entry["tries"] - 1])
    return today >= date.fromisoformat(entry["day"]) + pause


def extra_try(entry: Mapping[str, Any], file_format: str):
    # Before version 5, Fess could report a slow PDF as a parse error.
    if (
        file_format == "PDF"
        and entry.get("reader_version", 1) < 5
        and entry.get("status") == "unreadable"
        and entry.get("reason") == "parse_error"
    ):
        return True
    return (
        entry.get("status") == "failed"
        and entry.get("reason") == "reader-timeout"
        and entry["tries"] >= NO_MORE_TRIES
    )


def _suspicious(text: Mapping[str, Any], tried: Mapping[str, Any]):
    context = text["context"]
    if context["format"] == "CSV":
        layout = context.get("csv_layout")
        # Before version 4, a reader could be sure of a table that strict
        # CSV rejects. Version 5 can find another first line if version 4
        # wasn't sure.
        if layout is not None:
            return tried.get("reader_version", 1) < 4 or not layout["certain"]
        # A BOM-less UTF-16 header may have survived as spaced letters.
        spaced = any(
            len(name.split()) >= 3
            and all(len(word) == 1 for word in name.split())
            for name in context["columns"]
        )
        return len(context["columns"]) == 1 or spaced or tried.get("guessed")
    # Older reports had no page count. A short cover can hide a scan.
    pages = tried.get("page_count", 1)
    return (
        tried.get("time_cut")
        or tried.get("may_require_ocr")
        or len(text["index_text"]) < 128 * pages
    )


def has_newest_try(tried: Mapping[str, Any], file_format: str):
    """Whether the last try used the newest reader for this format."""
    return tried.get("reader_version", 1) >= NEWEST[file_format]


def _priority(
    text: Mapping[str, Any] | None,
    tried: Mapping[str, Any],
    file_format: str,
    fingerprint: str,
    today: date,
) -> bool | None:
    """Return whether this is a reread, or None when it should wait."""
    if tried.get("fingerprint") != fingerprint:
        tried = {}
    version = tried.get("reader_version", 1)
    if version < READER_VERSION and extra_try(tried, file_format):
        return True
    if not has_newest_try(tried, file_format):
        if text is not None:
            if _suspicious(text, tried):
                return True
            return None
        if tried.get("status") in {"empty", "unreadable", "unknown_columns"}:
            return True
    elif text is not None and tried.get("status") != "failed":
        return None
    if not _is_due(tried, today):
        return None
    return text is not None or bool(tried.get("reread"))


def _changed_at(resource: Mapping[str, Any]):
    """Order by the latest valid instant, including an optional rename."""
    changed = enrichment.file_timestamp(resource["last_modified"])
    if changed is None:
        raise ValueError("admitted file needs a valid last_modified")
    renamed = enrichment.file_timestamp(resource.get("metadata_modified"))
    return max(changed, renamed) if renamed else changed


class _Night(Protocol):
    bytes_left: int

    def has_time(self, size: int) -> bool: ...


_File = tuple[datetime, str, Mapping[str, Any], str]
_Groups = dict[tuple[bool, bool], list[_File]]
Turn = tuple[tuple[bool, bool], int, _File]


def _turns(
    due: _Groups,
    known: Mapping[str, Any],
    seen: set[str],
    byte_limit: int | None,
):
    room = resources.MAX_RESOURCES - len(known)
    for priority, group in sorted(due.items()):
        group.sort(key=lambda item: item[0], reverse=True)
        # A file that can never fit tonight mustn't occupy a slot ahead
        # of a smaller file from the same dataset.
        if byte_limit is not None:
            group.sort(key=lambda item: item[2]["size"] > byte_limit)
        start = len(seen) if priority == (False, False) else 0
        for turn, item in enumerate(group, start):
            if item[2]["id"] not in known:
                if not room:
                    continue
                room -= 1
            yield priority, turn, item


def _order(
    found: list[Turn],
    tried: Mapping[str, Mapping[str, Any]],
):
    def order(item: Turn):
        priority, turn, (changed, _, resource, _) = item
        if not any(priority):
            return priority, "", turn
        previous = tried.get(resource["id"], {})
        day = previous.get("day", changed.date().isoformat())
        return priority, day, turn

    found.sort(key=lambda item: item[2][0], reverse=True)
    found.sort(key=order)
    return found


def waiting(
    files: Mapping[str, Mapping[str, Mapping[str, Any]]],
    texts: dict[str, list[dict[str, Any]]],
    tried: Mapping[str, Mapping[str, Any]],
    today: date,
    *,
    byte_limit: int | None = None,
    reread: bool = True,
):
    """List the files that could be read tonight, in their order.

    Count past turns for new files. Within retries and rereads, the oldest
    attempt comes first. Keep the rounds until the night's time is known.

    :param files: The entries of the files at the source, by dataset.
    :param texts: The texts that the catalog has already, by dataset.
    """
    found: list[Turn] = []
    for dataset_id, entries in files.items():
        known = {
            item["context"]["resource_id"]: item
            for item in texts.get(dataset_id, [])
        }
        seen = set(known)
        due: _Groups = {}
        for identifier, resource in entries.items():
            current = fingerprint(resource)
            if not current:
                continue
            previous = tried.get(identifier, {})
            if previous.get("fingerprint") == current:
                seen.add(identifier)
            again = _priority(
                known.get(identifier),
                previous,
                resource["format"].strip().upper(),
                current,
                today,
            )
            if again is not None and (reread or not again):
                retry = not again and previous.get("fingerprint") == current
                due.setdefault((again, retry), []).append(
                    (_changed_at(resource), dataset_id, resource, current)
                )
        found.extend(_turns(due, known, seen, byte_limit))

    return _order(found, tried)


def night_order(
    files: Sequence[Turn],
    today: date,
    most: int,
    site: _Night,
):
    if len(files) <= most:
        return files

    # Give the oldest new file, retry and reread an early turn so a full
    # night or a failure cutoff can't crowd them out. Rotate on tiny limits.
    heads: dict[tuple[bool, bool], Turn] = {}
    for item in files:
        priority, turn, file = item
        size = file[2]["size"]
        if size > site.bytes_left or not site.has_time(size):
            continue
        # New files run newest first within a round. Take the last
        # eligible one in the first round, and the first of each retry.
        head = heads.setdefault(priority, item)
        if not any(priority) and head[1] == turn:
            heads[priority] = item
    first = list(heads.values())
    if len(first) > most:
        start = today.toordinal() % len(first)
        first = first[start:] + first[:start]
    return first + [item for item in files if item not in first]

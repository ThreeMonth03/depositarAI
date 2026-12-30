"""Which files the reader takes tonight, and in which order.

New files come first. Failed files get another try after some days, and files
with a doubtful result when a newer reader can find more in them.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta
from typing import Any, Protocol

from depositarai.catalog import resources
from depositarai.ckan_ids import CKAN_UUID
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
        or not CKAN_UUID.fullmatch(identity[0]["resource_id"])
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


def used_current_reader_for_format(tried: Mapping[str, Any], file_format: str):
    """Whether the last try used the newest reader for this format."""
    return tried.get("reader_version", 1) >= NEWEST[file_format]


def _is_reread(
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
    if not used_current_reader_for_format(tried, file_format):
        if text is not None:
            if _suspicious(text, tried):
                return True
            return None
        if tried.get("status") in {"empty", "unreadable", "unknown_columns"}:
            return True
    elif (
        text is not None
        and tried.get("status") != "failed"
        # A night can fail after it has read a file. Then the site still
        # has the text from before. Older lists don't name the text.
        and tried.get("profile_sha256") in (None, text.get("profile_sha256"))
    ):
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


def has_room(known: Sequence[Mapping[str, Any]], identifier: str):
    """A replacement uses its own place. Only retained texts fill places."""
    return len(known) < resources.MAX_RESOURCES or any(
        item["context"]["resource_id"] == identifier for item in known
    )


def _groups(
    dataset_id: str,
    entries: Mapping[str, Mapping[str, Any]],
    retained: Sequence[Mapping[str, Any]],
    tried: Mapping[str, Mapping[str, Any]],
    today: date,
    reread: bool,
):
    known = {item["context"]["resource_id"]: item for item in retained}
    seen = set(known)
    due: _Groups = {}
    for identifier, resource in entries.items():
        current = fingerprint(resource)
        if not current or not has_room(retained, identifier):
            continue
        previous = tried.get(identifier, {})
        same = previous.get("fingerprint") == current
        if same:
            seen.add(identifier)
        again = _is_reread(
            known.get(identifier),
            previous,
            resource["format"].strip().upper(),
            current,
            today,
        )
        if again is None or (again and not reread):
            continue
        retry = not again and same
        due.setdefault((again, retry), []).append(
            (_changed_at(resource), dataset_id, resource, current)
        )

    return due, len(seen)


def waiting(
    files: Mapping[str, Mapping[str, Mapping[str, Any]]],
    texts: dict[str, list[dict[str, Any]]],
    tried: Mapping[str, Mapping[str, Any]],
    today: date,
    *,
    reread: bool = True,
):
    """List the files that could be read tonight, in their order.

    Count past turns for new files. Within retries and rereads, the oldest
    attempt comes first. Keep the rounds until the night's time is known.

    :param files: The entries of the files at the source, by dataset.
    :param texts: The texts that the catalog has already, by dataset.
    """
    found: list[Turn] = []
    # The list of earlier tries knows a file only by its ID.
    counts = Counter(key for entries in files.values() for key in entries)
    for dataset_id, entries in files.items():
        entries = {k: item for k, item in entries.items() if counts[k] == 1}
        retained = texts.get(dataset_id, [])
        due, seen = _groups(
            dataset_id, entries, retained, tried, today, reread
        )
        for priority, group in due.items():
            group.sort(key=lambda item: item[0], reverse=True)
            start = seen if priority == (False, False) else 0
            for turn, item in enumerate(group, start):
                found.append((priority, turn, item))

    return _order(found, tried)


def _early_turns(files: Sequence[Turn], today: date, most: int):
    # Give the oldest new file, retry and reread an early turn so a full
    # night or a failure cutoff can't crowd them out. Rotate on tiny limits.
    heads: dict[tuple[bool, bool], Turn] = {}
    for item in files:
        priority, turn, _ = item
        # New files run newest first within a round. Take the last
        # eligible one in the first round, and the first of each retry.
        head = heads.setdefault(priority, item)
        if not any(priority) and head[1] == turn:
            heads[priority] = item
    early = list(heads.values())
    if len(early) > most:
        start = today.toordinal() % len(early)
        early = early[start:] + early[:start]
    return early


def night_order(
    files: Sequence[Turn],
    today: date,
    most: int,
    site: _Night,
):
    """Give each dataset one eligible file per round across all classes."""
    eligible: list[Turn] = []
    later: list[Turn] = []
    for item in files:
        size = item[2][2]["size"]
        if size <= site.bytes_left and site.has_time(size):
            eligible.append(item)
        else:
            later.append(item)

    if len(eligible) > most:
        early = _early_turns(eligible, today, most)
        eligible = early + [item for item in eligible if item not in early]

    # Keep the order within each round, even when the whole list fits.
    turns: Counter[str] = Counter()
    rounds: list[list[Turn]] = []
    for item in eligible:
        dataset = item[2][1]
        turn = turns[dataset]
        if turn == len(rounds):
            rounds.append([])
        rounds[turn].append(item)
        turns[dataset] += 1
    return [item for group in rounds for item in group] + later

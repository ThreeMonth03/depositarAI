"""Read new files, retry failures and revisit suspicious results.

The refresh does this between the download of the records and the build of the
catalog. A dataset can then be found by the contents of its files.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
import urllib.robotparser
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from http.client import HTTPException, InvalidURL
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urljoin

from depositarai import private_io
from depositarai.catalog import resources
from depositarai.catalog.build import normalize
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.errors import CatalogError
from depositarai.operations import refresh_policy
from depositarai.operations.documents import enrichment, extractor
from depositarai.operations.metadata_sync import transport
from depositarai.operations.metadata_sync.errors import MetadataSourceError
from depositarai.operations.shared.digests import canonical_json_sha256
from depositarai.serialization import strict_json
from depositarai.site import SITE

# A file that failed gets its next tries after so many days. Then it waits
# until its entry changes at the source.
NEXT_TRIES = (1, 7)
# The catalog binds each text to the exact image. Only a change in what
# the reader can recover should reopen old results, even across image builds.
READER_VERSION = 5
# Version 5 reads only some CSV files in another way.
_NEWEST = {"CSV": READER_VERSION, "PDF": 4}
NO_MORE_TRIES = len(NEXT_TRIES) + 1
FAILURES_IN_A_ROW = 3
# Allow a second group of files, even if the first three links are gone.
FAILURES_PER_NIGHT = 6
# A small catalog may always have new vectors for 50 datasets in one night.
LEAST = 40
# The reader gets 65 seconds to start, and kubectl 35 to find its address.
START_SECONDS = 100
# The reader stops after 25 seconds, and the answer has to come back.
READ_SECONDS = 30
CORPUS = "corpus.v2.jsonl.gz"
MEMORY = "files.json"
MAX_MEMORY_BYTES = 64 * 1024**2
_ERRORS = (OSError, ValueError, HTTPException, CatalogError)
_DAMAGED = (*_ERRORS, TypeError, LookupError, AttributeError, RecursionError)


class InvalidFileLimitError(ValueError):
    """A limit failed validation. Only the field name and bound are public."""

    def __init__(self, field: str):
        self.field = field
        super().__init__(refresh_policy.file_limit_message(field))


@dataclass(frozen=True)
class Limits:
    """What one night may do. The refresh settings can change each of them."""

    # They take about seven minutes, and give the index about 200 new vectors.
    per_night: int = 30
    reread_per_night: int = 3
    # The records take about 7 of their 25 minutes, so this fits into the rest.
    minutes: int = 10
    # Twice as much as 30 files usually have, against a night of huge files.
    mebibytes: int = 200
    # The source asks for this pause in its robots.txt.
    pause_seconds: int = 10

    def __post_init__(self):
        for name, value in vars(self).items():
            least = refresh_policy.FILE_LIMIT_MINIMUMS[name]
            if type(value) is not int or value < least:
                raise InvalidFileLimitError(name)


class _Reader(Protocol):
    image: str

    def wait(self) -> None: ...
    def answers(self) -> bool: ...
    def read(self, raw: bytes, file_format: str, encoding: str) -> Any: ...


class StoppedError(Exception):
    """The reading ends early. The message is the reason for the result."""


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
        tried.get("may_require_ocr") or len(text["index_text"]) < 128 * pages
    )


def _has_newest_try(tried: Mapping[str, Any], file_format: str):
    """Whether the last try used the newest reader for this format."""
    return tried.get("reader_version", 1) >= _NEWEST[file_format]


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
    if not _has_newest_try(tried, file_format):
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


def _keep_csv_layout(
    previous: Mapping[str, Any], current: Mapping[str, Any]
) -> bool | None:
    """Prefer a checked layout or a recovered table after a tentative title."""
    old = previous.get("csv_layout")
    new = current.get("csv_layout")
    if not old or not new:
        return None
    if old["certain"] != new["certain"]:
        # A fresh warning on the same names must withdraw the old recipe.
        return old["certain"] and previous["columns"] != current["columns"]
    if old["certain"] or not new["separator"]:
        return None
    if new["header_line"] > old["header_line"]:
        return False
    if new["column_count"] > old["column_count"]:
        return False
    return None


def _keep_previous(
    previous: Mapping[str, Any], current: Mapping[str, Any] | None
):
    if current is None:
        return True
    # _previous has already checked the resource and downloaded digest.
    keep = _keep_csv_layout(previous["context"], current["context"])
    if keep is not None:
        return keep
    old, new = previous["index_text"], current["index_text"]
    old_columns = previous["context"]["columns"]
    new_columns = current["context"]["columns"]
    return (
        (old == new and old_columns == new_columns)
        or len(new_columns) < len(old_columns)
        or 10 * len(new) <= 9 * len(old)
    )


def _changed_at(resource: Mapping[str, Any]):
    """Order by the latest valid instant, including an optional rename."""
    changed = enrichment.file_timestamp(resource["last_modified"])
    if changed is None:
        raise ValueError("admitted file needs a valid last_modified")
    renamed = enrichment.file_timestamp(resource.get("metadata_modified"))
    return max(changed, renamed) if renamed else changed


_File = tuple[datetime, str, Mapping[str, Any], str]
_Groups = dict[tuple[bool, bool], list[_File]]
_Turn = tuple[tuple[bool, bool], int, _File]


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
    found: list[_Turn],
    tried: Mapping[str, Mapping[str, Any]],
    most: int | None,
):
    def order(item: _Turn):
        priority, turn, (changed, _, resource, _) = item
        if not any(priority):
            return priority, "", turn
        previous = tried.get(resource["id"], {})
        day = previous.get("day", changed.date().isoformat())
        return priority, day, turn

    found.sort(key=lambda item: item[2][0], reverse=True)
    found.sort(key=order)
    if most is not None and len(found) > most and not any(found[0][0]):
        first_round = found[0][:2]
        oldest = next(
            item for item in reversed(found) if item[:2] == first_round
        )
        found.remove(oldest)
        found.insert(0, oldest)
    return [(*item[1:], priority[0]) for priority, _, item in found]


def waiting(
    files: Mapping[str, Mapping[str, Mapping[str, Any]]],
    texts: dict[str, list[dict[str, Any]]],
    tried: Mapping[str, Mapping[str, Any]],
    today: date,
    *,
    byte_limit: int | None = None,
    reread: bool = True,
    most: int | None = None,
):
    """List the files that could be read tonight, in their order.

    Count past turns for new files. Within retries and rereads, the oldest
    attempt comes first. The nightly limit decides how to share the turns.

    :param files: The entries of the files at the source, by dataset.
    :param texts: The texts that the catalog has already, by dataset.
    """
    found: list[_Turn] = []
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

    return _order(found, tried, most)


_Due = tuple[str, Mapping[str, Any], str, bool]


def _night_order(
    files: Sequence[_Due],
    tried: Mapping[str, Any],
    today: date,
    most: int,
    bytes_left: int,
):
    if len(files) <= most:
        return files

    # Give the oldest new file, retry and reread an early turn so a full
    # night or a failure cutoff can't crowd them out. Rotate on tiny limits.
    heads: dict[tuple[bool, bool], _Due] = {}
    for item in files:
        _, resource, current, again = item
        if resource["size"] <= bytes_left:
            # A changed file counts as new, as in waiting().
            previous = tried.get(resource["id"], {})
            retry = not again and previous.get("fingerprint") == current
            heads.setdefault((again, retry), item)
    first = list(heads.values())
    if len(first) > most:
        start = today.toordinal() % len(first)
        first = first[start:] + first[:start]
    return first + [item for item in files if item not in first]


class _Site:
    """Ask the source for one file at a time, as its robots.txt allows."""

    def __init__(self, limits: Limits, deadline: float):
        self.deadline = deadline
        self.bytes_left = limits.mebibytes * 1024**2
        self.pace = transport.Pace(limits.pause_seconds)
        # The last request was for the records.
        self.pace.wait_from_now()
        self.rules = urllib.robotparser.RobotFileParser()
        rules = self.get(urljoin(SITE.address, "/robots.txt"))
        self.rules.parse(rules.decode("utf-8").splitlines())
        asked = int(self.rules.crawl_delay(transport.USER_AGENT) or 0)
        self.pace.seconds = max(limits.pause_seconds, asked)
        self.pace.wait_from_now()

    def allows(self, url: str):
        return self.rules.can_fetch(transport.USER_AGENT, url)

    def get(self, url: str):
        raw = self.pace.fetch(
            transport.fetch_file,
            url,
            deadline=self.deadline,
            limit=extractor.MAX_INPUT_BYTES,
        )
        self.bytes_left -= len(raw)
        return raw

    def has_time(self):
        needed = (
            self.pace.seconds + transport.FILE_TIMEOUT_SECONDS + READ_SECONDS
        )
        return time.monotonic() + needed < self.deadline


def _encoding(raw: bytes, file_format: str):
    """Tell the encodings apart that CSV files from Taiwan have."""
    if file_format == "CSV":
        if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
            return "utf-16"
        try:
            raw.decode("utf-8")
        except UnicodeDecodeError:
            return "cp950"
    return "utf-8"


def _entry(
    reader: _Reader,
    raw: bytes,
    digest: str,
    resource: Mapping[str, Any],
    dataset_url: str,
    manifest_sha256: str,
    attempt: dict[str, Any],
):
    """Return what came out of a file, and its entry for the catalog."""
    file_format = resource["format"].strip().upper()
    report = extractor.validate_report(
        reader.read(raw, file_format, attempt["encoding"]),
        expected_format=file_format,
        header_policy="first_record",
    )
    if report["input_sha256"] != digest:
        raise extractor.ExtractorError("document_extractor_input_changed")
    if "page_count" in report:
        attempt["page_count"] = report["page_count"]
        attempt["may_require_ocr"] = report["may_require_ocr"]
    if report["status"] in {"unsupported_format", "parse_error"}:
        attempt["reason"] = (
            "protected"
            if report.get("password_required")
            else report["status"]
        )
        return "unreadable", None
    text = normalize.resource_profile_content(
        file_format,
        name=resource.get("name") or "",
        columns=report["columns"],
        text=report["text"],
        counters={},
    )
    if not text["index_text"]:
        if file_format == "CSV" and report["status"] == "ok":
            return "unknown_columns", None
        return "empty", None
    evidence = normalize.csv_evidence(report, text)
    return "read", {
        "context": {
            "resource_id": resource["id"],
            "name": text["name"],
            "format": file_format,
            "url": resources.resource_url(dataset_url, resource["id"]),
            "columns": text["columns"],
            "excerpt": text["excerpt"],
            **evidence.get("context", {}),
        },
        "index_text": text["index_text"],
        **evidence.get("private", {}),
        "source_manifest_sha256": manifest_sha256,
        "content_sha256": digest,
        "extractor_image_id": reader.image,
        # In the texts from November, these are the digests of a larger report
        # and of the reader's source. No program compares them.
        "profile_sha256": canonical_json_sha256(report),
        "extractor_source_sha256": reader.image.removeprefix("sha256:"),
        "acquired_at": int(time.time()),
        "truncated": report["text_truncated"] or text["truncated"],
    }


def http_reason(status: int):
    """Return the fixed file problem for a recorded HTTP status."""
    if type(status) is not int or not 100 <= status <= 599:
        raise ValueError
    if status in (404, 410):
        return "not-found"
    if 300 <= status < 400:
        return "redirect"
    if status in (401, 403, 429):
        return "refused"
    return "http"


def _download_failure(error: Exception, attempt: dict[str, Any]):
    """Keep only fixed observations, never the source's words or address."""
    if isinstance(error, (InvalidURL, UnicodeError)):
        return "invalid-url"
    if isinstance(error, TimeoutError):
        return "timeout"
    if not isinstance(error, MetadataSourceError):
        return (
            "connection"
            if isinstance(error, (OSError, HTTPException))
            else "download"
        )
    status = error.http_status
    if type(status) is int and 100 <= status <= 599:
        attempt["http_status"] = status
        return http_reason(status)
    return {
        "timeout": "timeout",
        "source_page_limit": "size",
        "source_http_headers": "headers",
        "source_connection_failed": "connection",
    }.get(error.code, "download")


def _source_failure(entry: Mapping[str, Any]):
    # Repeated access denials can be a restriction on the whole client.
    status = entry.get("http_status")
    return entry["reason"] in {
        "refused",
        "timeout",
        "connection",
        "download",
    } or (status is not None and status >= 500)


def _reader_failure(error: Exception):
    if isinstance(error, TimeoutError) or (
        isinstance(error, MetadataSourceError)
        and (error.code == "timeout" or error.http_status == 504)
    ):
        return "reader-timeout"
    return "reader"


def read_memory(fd: int) -> dict[str, Any]:
    """Read the private list under the caller's lock without repairing it."""
    raw = private_io.read_file(
        fd, MEMORY, mode=0o600, max_bytes=MAX_MEMORY_BYTES
    )
    memory = strict_json(raw)
    for entry in memory["tried"].values():
        _validate_attempt(entry)
    return memory


def _validate_reason(entry: Mapping[str, Any]):
    status = entry["status"]
    cause = entry.get("reason")
    if "http_status" in entry:
        expected = http_reason(entry["http_status"])
        # Earlier lists called redirects "http".
        if cause == "http" and expected == "redirect":
            expected = "http"
        if status != "failed" or cause != expected:
            raise ValueError
    elif cause is not None and cause not in {
        "failed": {
            "timeout",
            "connection",
            "invalid-url",
            "size",
            "headers",
            "download",
            "reader",
            "reader-timeout",
            "interrupted",
        },
        "unreadable": {"protected", "unsupported_format", "parse_error"},
    }.get(status, ()):
        raise ValueError


def attempt_count(entry: Mapping[str, Any]):
    """Older terminal entries may have reached the ceiling on the first try."""
    if "attempts" in entry:
        return entry["attempts"]
    if entry["status"] == "failed" or entry["tries"] < NO_MORE_TRIES:
        return entry["tries"]
    return None


def _validate_attempt(entry: Mapping[str, Any]):
    if not re.fullmatch(r"[0-9a-f]{64}", entry["fingerprint"]):
        raise ValueError
    if date.fromisoformat(entry["day"]).isoformat() != entry["day"]:
        raise ValueError
    if entry["status"] not in {
        "read",
        "empty",
        "failed",
        "unreadable",
        "unknown_columns",
    }:
        raise ValueError
    for field in ("tries", "attempts", "reader_version"):
        number = entry.get(field, 1)
        if field == "attempts" and number is None:
            continue
        if type(number) is not int or number < 1:
            raise ValueError
    if "tries" not in entry or entry["tries"] > NO_MORE_TRIES:
        raise ValueError
    pages = entry.get("page_count", 1)
    if type(pages) is not int or pages < 0:
        raise ValueError
    if type(entry.get("may_require_ocr", False)) is not bool:
        raise ValueError
    _validate_reason(entry)


def _load(fd: int) -> tuple[dict[str, Any], bytes | None]:
    """Read files.json. The list starts again if the file is damaged."""
    try:
        memory = read_memory(fd)
        return memory, private_io.canonical(memory)
    except FileNotFoundError:
        return {"tried": {}}, None
    except _DAMAGED as error:
        detail = type(error).__name__
        print(f"k3s_refresh_files_list_damaged {detail}", file=sys.stderr)
        os.replace(MEMORY, MEMORY + ".damaged", src_dir_fd=fd, dst_dir_fd=fd)
        return {"tried": {}}, None


@contextmanager
def _memory(root: str | Path):
    """Give what earlier nights have tried. The refresh has the lock."""
    fd = private_io.open_directory(root)

    def save(*, final: bool = False):
        nonlocal saved
        encoded = private_io.canonical(memory)
        if final and encoded == saved:
            return
        private_io.write_file(
            fd, MEMORY, encoded, replace=True, max_bytes=MAX_MEMORY_BYTES
        )
        saved = encoded

    try:
        memory, saved = _load(fd)
        try:
            yield memory, save
        finally:
            save(final=True)
    finally:
        os.close(fd)


class PendingExtraction:
    """The step for ``stage-catalog``. The refresh goes on if it fails."""

    def __init__(
        self,
        reader: _Reader,
        limits: Limits,
        root: str | Path,
        manifest_sha256: str,
    ):
        self.reader = reader
        self.limits = limits
        self.root = root
        # The catalog that the site uses at the start of the night.
        self.manifest_sha256 = manifest_sha256
        self.today = datetime.now(timezone.utc).date()
        self._removed = False
        self.causes: dict[str, int] = {}
        # What came out, for the result of the refresh.
        self.counts = dict.fromkeys(
            (
                "read",
                "partial",
                "empty",
                "unknown_columns",
                "unreadable",
                "failed",
                "waiting",
                "reread",
                "kept",
            ),
            0,
        )

    def __call__(
        self,
        routed_bundle: tuple[Path, CatalogBundle],
        built: Mapping[str, Any],
        texts: dict[str, list[dict[str, Any]]],
        deadline: float,
    ):
        """Add the texts of some files to ``texts``, which has them by dataset.

        :param routed_bundle: The path and the catalog that the site uses.
        :param built: The new catalog, with all records but without texts.
        """
        started = time.monotonic()
        deadline = min(deadline, started + self.limits.minutes * 60)
        stopped_by = {}
        try:
            with _memory(self.root) as (self.memory, self.save):
                try:
                    self._read(routed_bundle, built, texts, deadline)
                finally:
                    if not self.counts["read"] and not self._removed:
                        self.memory.pop("catalog", None)
        except StoppedError as reason:
            stopped_by["stopped_by"] = str(reason)
        except Exception as error:  # noqa: BLE001
            # The catalog of this night is worth more than its new texts.
            detail = type(error).__name__
            print(f"k3s_refresh_files_failed {detail}", file=sys.stderr)
            stopped_by["stopped_by"] = "step_failed"
        seconds = round(time.monotonic() - started)
        if self.causes:
            stopped_by["causes"] = self.causes
        return {**self.counts, "seconds": seconds, **stopped_by}

    def _read(
        self,
        routed_bundle: tuple[Path, CatalogBundle],
        built: Mapping[str, Any],
        texts: dict[str, list[dict[str, Any]]],
        deadline: float,
    ):
        # The last night read files, but its catalog didn't get to the site.
        # Tonight goes without, in case the files were the reason.
        if self.memory.pop("catalog", None) == self.manifest_sha256:
            raise StoppedError("last_night_unused")
        path, bundle = routed_bundle
        new = built["bundle_path"], built["manifest_sha256"]
        files = enrichment.snapshot_resources(*new)
        self._forget(files)
        due = waiting(
            files,
            texts,
            self.memory["tried"],
            self.today,
            byte_limit=self.limits.mebibytes * 1024**2,
            reread=bool(self.limits.reread_per_night),
            most=self.limits.per_night,
        )
        self.counts["waiting"] = len(due)
        if not due:
            return
        before = enrichment.catalog_lines(path, bundle.manifest_sha256, CORPUS)
        after = enrichment.catalog_lines(*new, CORPUS)
        corpus = {row["dataset_id"]: row for row in map(json.loads, after)}
        changed = {
            json.loads(line)["dataset_id"] for line in set(after) - set(before)
        }
        # A file with another hash has lost its text already, but the corpus
        # doesn't have the hash.
        for row in bundle.documents:
            known = texts.get(row["dataset_id"], [])
            if len(known) < len(row["resource_context"]):
                changed.add(row["dataset_id"])
        # A dataset with a new text gets all its vectors again. The refresh
        # gives up at 5 % of the datasets or 200 changes, so stay below that.
        room = min(max(len(after) // 25, LEAST), 160) - len(changed)
        if room <= 0:
            raise StoppedError("many_changes")
        if time.monotonic() + START_SECONDS > deadline:
            raise StoppedError("time_up")
        self.reader.wait()
        try:
            site = _Site(self.limits, deadline)
        except _ERRORS:
            self.causes["robots"] = 1
            raise StoppedError("source_refused") from None
        due = [item for item in due if site.allows(item[1]["url"])]
        self.counts["waiting"] = len(due)
        if not due:
            self.causes["robots"] = 1
            raise StoppedError("source_refused")
        most = min(self.limits.per_night, room)
        self._read_all(due, site, texts, corpus, new[1], most)

    def _forget(
        self,
        files: Mapping[str, Mapping[str, Mapping[str, Any]]],
    ):
        """Keep the reader version even after its text reaches the site."""
        tried = self.memory["tried"]
        self.memory["tried"] = {
            key: tried[key]
            for entries in files.values()
            for key, resource in entries.items()
            if key in tried
            and tried[key]["fingerprint"] == fingerprint(resource)
        }

    def _wait_for_reader(self, site: _Site):
        # The last file can have ended the service, which then comes back.
        while not self.reader.answers():
            if not site.has_time():
                raise StoppedError("reader_failed")
            time.sleep(2)
        if not site.has_time():
            raise StoppedError("time_up")

    def _read_all(
        self,
        files: Sequence[_Due],
        site: _Site,
        texts: dict[str, list[dict[str, Any]]],
        corpus: Mapping[str, Mapping[str, Any]],
        manifest_sha256: str,
        most: int,
    ):
        previous = None
        consecutive = 0
        rereads_left = self.limits.reread_per_night
        ordered = _night_order(
            files, self.memory["tried"], self.today, most, site.bytes_left
        )
        for dataset_id, resource, fingerprint, again in ordered:
            if not most:
                break
            if again and not rereads_left:
                continue
            if resource["size"] > site.bytes_left:
                continue
            if self.counts["failed"] >= FAILURES_PER_NIGHT:
                raise StoppedError("many_failures")
            self._wait_for_reader(site)
            self._write_down(resource, fingerprint, again)
            most -= 1
            rereads_left -= int(again)
            self.counts["waiting"] -= 1
            reason = self._try_file(
                site, resource, corpus[dataset_id], texts, manifest_sha256
            )
            consecutive = consecutive + 1 if reason == previous else 1
            previous = reason
            if reason and consecutive == FAILURES_IN_A_ROW:
                raise StoppedError(reason)

    def _try_file(
        self,
        site: _Site,
        resource: Mapping[str, Any],
        dataset: Mapping[str, Any],
        texts: dict[str, list[dict[str, Any]]],
        manifest_sha256: str,
    ):
        entry = self.memory["tried"][resource["id"]]
        try:
            raw = site.get(resource["url"])
        except _ERRORS as error:
            entry["reason"] = _download_failure(error, entry)
            stop = "source_refused" if _source_failure(entry) else None
        else:
            self.counts["reread"] += int(entry["reread"])
            try:
                self._add(raw, resource, dataset, texts, manifest_sha256)
            except _ERRORS as error:
                entry["reason"] = _reader_failure(error)
                stop = "reader_failed"
            else:
                return None
        self.counts["failed"] += 1
        cause = entry["reason"]
        self.causes[cause] = self.causes.get(cause, 0) + 1
        return stop

    def _write_down(
        self, resource: Mapping[str, Any], fingerprint: str, reread: bool
    ):
        """Count a try before it starts, in case it ends this program."""
        identifier = resource["id"]
        file_format = resource["format"].strip().upper()
        before = self.memory["tried"].get(identifier, {})
        same = before.get("fingerprint") == fingerprint
        # Even a successful read spends a try when its catalog fails.
        retry = same and (
            _has_newest_try(before, file_format)
            or (before.get("status") == "failed" and not reread)
        )
        # A terminal result sets tries to NO_MORE_TRIES even on its first
        # night. The actual count belongs to the observation, not the queue.
        attempts = attempt_count(before) if same else 0
        self.memory["tried"][identifier] = {
            "fingerprint": fingerprint,
            "reader_version": READER_VERSION,
            "reread": reread,
            "status": "failed",
            "reason": "interrupted",
            "attempts": attempts + 1 if attempts is not None else None,
            "tries": before["tries"] + 1 if retry else 1,
            "day": self.today.isoformat(),
        }
        self.memory["catalog"] = self.manifest_sha256
        self.save()

    def _previous(
        self,
        texts: dict[str, list[dict[str, Any]]],
        dataset_id: str,
        identifier: str,
        digest: str,
    ):
        # A replacement invalidates the old text even if the reader fails.
        known = texts.get(dataset_id, [])
        for item in known:
            if item["context"]["resource_id"] != identifier:
                continue
            if item["content_sha256"] == digest:
                return item
            known.remove(item)
            if not known:
                del texts[dataset_id]
            self._removed = True
            break
        return None

    def _add(
        self,
        raw: bytes,
        resource: Mapping[str, Any],
        dataset: Mapping[str, Any],
        texts: dict[str, list[dict[str, Any]]],
        manifest_sha256: str,
    ):
        """Add a text, or raise the error that would stop the whole build."""
        entry = self.memory["tried"][resource["id"]]
        entry.pop("reason")
        digest = hashlib.sha256(raw).hexdigest()
        dataset_id = dataset["dataset_id"]
        previous = self._previous(texts, dataset_id, resource["id"], digest)
        encoding = _encoding(raw, resource["format"].strip().upper())
        entry["encoding"] = encoding
        entry["guessed"] = encoding == "cp950" or (
            encoding == "utf-8"
            and b"\0" in raw
            and resource["format"].strip().upper() == "CSV"
        )
        status, text = _entry(
            self.reader,
            raw,
            digest,
            resource,
            dataset["url"],
            manifest_sha256,
            entry,
        )
        if previous and _keep_previous(previous, text):
            self.counts["kept"] += 1
            entry["status"] = status
            entry["profile_sha256"] = previous["profile_sha256"]
            entry["tries"] = NO_MORE_TRIES
            if not text:
                self.counts[status] += 1
            return
        if text:
            known = texts.get(dataset_id, [])
            known = [item for item in known if item is not previous]
            known.append(text)
            known.sort(key=lambda item: item["context"]["resource_id"])
            normalize.resource_enrichment(dataset, known, {}, sealed=True)
            texts[dataset_id] = known
            entry["profile_sha256"] = text["profile_sha256"]
            if entry.get("may_require_ocr"):
                self.counts["partial"] += 1
        else:
            entry["tries"] = NO_MORE_TRIES
        entry["status"] = status
        self.counts[status] += 1

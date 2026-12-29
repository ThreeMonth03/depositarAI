"""Show file problems from the saved catalog without contacting the source."""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from collections.abc import Callable, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from depositarai import private_io
from depositarai.catalog.errors import CatalogError
from depositarai.operations import refresh_policy
from depositarai.serialization import strict_json

from . import record

_CAUSES = {
    "not-found": "Server reported missing (404 or 410)",
    "refused": "Server refused access (401, 403 or 429)",
    "redirect": "Server returned a redirect (3xx)",
    "invalid-url": "The client could not send this address",
    "http": "Other HTTP response",
    "timeout": "Download timed out",
    "connection": "Connection failed",
    "headers": "Unexpected response headers",
    "size": "File too large or length invalid",
    "download": "Download failed",
    "reader-timeout": "Reader timed out",
    "reader": "Reader failed",
    "interrupted": "Attempt interrupted",
    "failed": "Download or reading failed",
    "unreadable": "File unreadable",
    "unsupported_format": "Format differs from the catalog",
    "protected": "PDF requires a password",
    "parse_error": "Could not read the file",
    "partial": "Some PDF pages gave no text",
    "empty": "No text found",
    "unknown_columns": "CSV column names unclear",
    "address": "Invalid or repeatedly encoded address",
}


def _address_problem(value: str):
    """Check the catalog address, independently of download eligibility."""
    from depositarai.catalog.formats import web_url

    parts = web_url(value)
    return (
        parts is None
        or not parts.hostname
        or bool(
            re.search(r"[\s\x00-\x1f\x7f<>^|%/#?@\\]", unquote(parts.hostname))
        )
        or bool(re.search(r"%25[0-9a-fA-F]{2}", parts.path))
    )


def _observation(entry: Mapping[str, Any]):
    from depositarai.operations.documents import pending_extraction

    status = entry["status"]
    cause = entry.get("reason", status)
    if "http_status" in entry:
        cause = pending_extraction.http_reason(entry["http_status"])
    if cause == "read" and entry.get("may_require_ocr") is True:
        cause = "partial"
    return cause, {
        "last_try": entry["day"],
        "attempts": pending_extraction.attempt_count(entry),
        "http_status": entry.get("http_status"),
    }


def _safe_name(value: str):
    # A publisher can put a contact address in any of these fields.
    return re.sub(r"(?<!\S)\S*@\S*", "[email removed]", value)


def _findings(file: dict[str, Any], tried: Mapping[str, Any]):
    from depositarai.operations.documents import file_turns

    causes = []
    if _address_problem(file.get("url") or ""):
        causes.append("address")
    entry = tried.get(file.get("id") or "")
    if not entry or file_turns.fingerprint(file) != entry["fingerprint"]:
        return causes, {
            "last_try": None,
            "attempts": None,
            "http_status": None,
        }
    cause, observation = _observation(entry)
    if cause != "read":
        causes.append(cause)
    return causes, observation


def _problems(package: dict[str, Any], tried: Mapping[str, Any]):
    from depositarai.catalog import metadata

    findings = []
    for file in package.get("resources") or []:
        causes, observation = _findings(file, tried)
        if causes:
            findings.append((file.get("id"), causes, observation))
    if not findings:
        return

    _, url, dataset = metadata.clean_package(package, {})
    org = dataset["organization"]
    publisher = _safe_name(org["title"] or org["name"] or org["id"])
    title = _safe_name(dataset["title"] or dataset["name"])
    names = {item["id"]: item["name"] for item in dataset["resources"]}
    for identifier, causes, observation in findings:
        row = {
            "dataset": title,
            "url": url,
            "file": _safe_name(names.get(identifier) or identifier or ""),
            **observation,
        }
        for cause in causes:
            yield cause, publisher, row


def settings(path: Path, set_site: Callable[[object], None]):
    path = path.absolute()
    with private_io.opened_directory(path.parent) as fd:
        config = strict_json(
            private_io.read_file(
                fd, path.name, mode=0o600, max_bytes=record.MAX_BYTES
            )
        )

    if "environment" in config:
        set_site(config["environment"])
    return config


@contextmanager
def active_catalog(config: Mapping[str, Any]):
    """Hold the refresh lock while a report reads the saved catalog."""
    root = Path(config["root"])
    with private_io.locked_directory(root) as fd:
        try:
            journal = record.read_record(fd)
        except FileNotFoundError:
            active = record.initial_catalog(config["seed"])
            source = "seed"
        else:
            record.require_clear_journal(journal)
            active = journal["active"]
            source = record.STATE
        yield fd, active, source


def _snapshot(config: Mapping[str, Any]):
    from depositarai.catalog.layout import SOURCE_NAME
    from depositarai.operations.documents import enrichment, pending_extraction

    with active_catalog(config) as (fd, active, source):
        has_attempts = True
        try:
            tried = pending_extraction.read_memory(fd)["tried"]
        except FileNotFoundError:
            has_attempts = False
            tried = {}
        lines = enrichment.catalog_lines(
            active["bundle_path"], active["manifest"], SOURCE_NAME
        )
    return lines, tried, source, has_attempts, active["manifest"]


def _report(config: Mapping[str, Any], selected: str | None):
    from .reader import limits

    reading_enabled = "files" in config and bool(limits(config).per_night)
    lines, tried, source, has_attempts, manifest = _snapshot(config)
    counts = dict.fromkeys(_CAUSES, 0)
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for line in lines:
        for cause, publisher, row in _problems(strict_json(line), tried):
            counts[cause] += 1
            if selected == cause:
                groups[publisher].append(row)
    result = {
        "catalog_source": source,
        "catalog_manifest_sha256": manifest,
        "has_attempts_file": has_attempts,
        "reading_enabled": reading_enabled,
        "causes": [
            {"cause": cause, "description": _CAUSES[cause], "files": count}
            for cause, count in counts.items()
            if cause == selected or (selected is None and count)
        ],
    }
    if selected:
        result["publishers"] = [
            {"publisher": name or "Publisher unknown", "files": files}
            for name, files in sorted(groups.items())
        ]
    return result


def _print_file(row: Mapping[str, Any]):
    print(row["dataset"], row["url"], row["file"], sep="\n")
    if row["last_try"]:
        status = f"HTTP {row['http_status']} · " if row["http_status"] else ""
        count = row["attempts"] or "unknown"
        print(f"{status}Last try {row['last_try']} UTC · Attempts {count}")
    print()


def _print(report: Mapping[str, Any]):
    if report["catalog_source"] == "seed":
        print("No refresh.json yet, so this is the site's first catalog.")
    if not report["has_attempts_file"]:
        print("No files.json yet, so only faulty addresses are shown.")
    if not report["reading_enabled"]:
        print("File reading is off.")
    elif report["has_attempts_file"] and not report["causes"]:
        print("No problems found in the files tried so far.")
    for cause in report["causes"]:
        print(f"{cause['files']}  {cause['cause']}  {cause['description']}")
    if report["causes"] and "publishers" not in report:
        largest = max(report["causes"], key=lambda row: row["files"])
        print(
            f"Try depositarai file-problems CONFIG --cause {largest['cause']}"
        )
    for group in report.get("publishers", []):
        print(f"\n{group['publisher']}")
        for row in group["files"]:
            _print_file(row)


READ_ERRORS = (
    CatalogError,
    OSError,
    ValueError,
    TypeError,
    LookupError,
    AttributeError,
    RecursionError,
    OverflowError,
)


def failed(error: BaseException, advice: str):
    """Tell the operator what to do when a report can't read the catalog."""
    if isinstance(error, record.SlotPendingError):
        code = {"error_code": str(error)}
        advice = refresh_policy.next_step(code)["next_step"]
    elif isinstance(error, BlockingIOError):
        advice = "Refresh busy. Try again later."
    elif isinstance(error, FileNotFoundError):
        advice = (
            "A file is missing. Check the path of refresh-settings.json, "
            "and the refresh root and catalog folder that it names."
        )
    print(advice, file=sys.stderr)
    return 1


def main(set_site: Callable[[object], None]):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("config", type=Path, help="refresh-settings.json")
    parser.add_argument(
        "--cause", choices=tuple(_CAUSES), help="list files by publisher"
    )
    parser.add_argument("--json", action="store_true", help="print JSON")
    args = parser.parse_args()
    try:
        config = settings(args.config, set_site)
        report = _report(config, args.cause)
    except READ_ERRORS as error:
        return failed(
            error,
            "Check access to the refresh settings, files.json and catalog.",
        )
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        _print(report)
    return 0

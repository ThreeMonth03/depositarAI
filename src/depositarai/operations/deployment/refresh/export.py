"""Write the routed catalog as one compressed SQLite file for download."""

import gzip
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from collections.abc import Collection, Mapping
from contextlib import ExitStack, closing
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from depositarai import private_io
from depositarai.catalog import export
from depositarai.catalog.choices import CKAN_CHOICES
from depositarai.catalog.layout import RESOURCE_CONTEXT_NAME
from depositarai.catalog.metadata import ordered_resources
from depositarai.conditions.predicates import (
    condition_fields,
    resource_formats,
)
from depositarai.operations.shared.paths import repository_root
from depositarai.serialization import strict_json

from . import cluster as refresh_cluster
from . import status, withdrawal_status
from .record import start_on
from .timing import start_time

# systemd stops the refresh after 76 minutes. The file takes less than a
# minute, so two minutes are plenty.
LATEST_START = timedelta(minutes=74)


def offered(root: Path | str):
    """Name the file for download.

    The gateway of the website sees its folder and nothing else of the cache,
    because the catalog beside it names contact persons.
    """
    return Path(root) / "cache/download/catalog.sqlite.gz"


def write(config: Path, result: Mapping[str, Any], *, scheduled: bool = True):
    """Check the download after a refresh, even on an unchanged night.

    The withdrawal list can have changed nevertheless. The result is recorded
    and printed before this.
    """
    limit = LATEST_START if scheduled else None
    if result["status"] in {"refreshed", "unchanged"}:
        _attempt(config, limit, keep_current=result["status"] == "unchanged")
    elif result["status"] == "failed":
        # A restored archive may predate a withdrawal even if the night
        # stopped before reading the catalog.
        _attempt(config, limit, keep_current=True, existing_only=True)


def replace_outdated(config: Path):
    """Write the file if it is missing or doesn't fit the present state.

    The routed catalog, withdrawal list or revision can change without a
    new file, for example after a crash or an older release.
    """
    _attempt(config, keep_current=True)


def _attempt(
    config: Path,
    latest_start: timedelta | None = None,
    *,
    keep_current: bool = False,
    existing_only: bool = False,
):
    settings = strict_json(config.read_bytes())
    root = Path(settings["root"])
    if existing_only and not offered(root).exists():
        return
    with ExitStack() as lock:
        try:
            fd = lock.enter_context(private_io.locked_directory(root))
        except BlockingIOError:
            return
        except OSError as error:
            _failed(type(error).__name__)
            return

        try:
            now = datetime.now(timezone.utc)
            if latest_start:
                start = start_on(now, start_time(settings))
                if now >= start + latest_start:
                    raise TimeoutError
            _write(settings, fd, keep_current=keep_current)
        except Exception as error:  # noqa: BLE001
            # An older file can include a dataset that is now withdrawn.
            detail = type(error).__name__
            try:
                offered(root).unlink(missing_ok=True)
            except OSError as refused:
                detail += f" older_file_not_deleted {type(refused).__name__}"
            _failed(detail)
        else:
            status.record_download(failed=False)


def _failed(detail: str):
    print(f"k3s_refresh_catalog_file_failed {detail}", file=sys.stderr)
    status.record_download(failed=True)


def filter_facts(metadata: Mapping[str, Any]):
    """Keep what the filters of the site read from a sealed dataset."""
    fields = condition_fields(metadata)
    start, end = (
        date.fromordinal(fields[side + "_lo"]).year
        if fields["time_status"] in ("complete", "partial")
        and fields[side + "_known"]
        else None
        for side in ("start", "end")
    )
    return export.FilterFacts(
        (start, end),
        fields["file_years_outside_coverage"],
        [resource_formats(entry) for entry in metadata["resource_evidence"]],
        {choice.name: choice.values(metadata) for choice in CKAN_CHOICES},
        from_title=fields["time_source"] == "title",
    )


def _in_sealed_order(record: Mapping[str, Any]):
    """Put the files of a record into the order of the sealed evidence."""
    files = ordered_resources(record.get("resources") or (), {}, record["id"])
    return {**record, "resources": [raw for _, raw in files]}


def write_copy(
    folder: Path,
    sealed: Mapping[str, Mapping[str, Any]],
    withdrawn: Collection[str],
    output: Path,
):
    """Write a verified catalog as SQLite, with what the filters read."""
    records = export.read_records(folder / "source.jsonl.gz")
    return export.export(
        (
            _in_sealed_order(record)
            for record in records
            if record["id"].lower() not in withdrawn
        ),
        output,
        contents=export.read_contents(folder / RESOURCE_CONTEXT_NAME),
        filters={key: filter_facts(row) for key, row in sealed.items()},
    )


def _write(config: Mapping[str, Any], fd: int, *, keep_current: bool):
    # The hourly check also imports this module.
    from depositarai.operations.deployment.refresh import visibility

    root = Path(config["root"])
    target, plain = offered(root), root / "catalog.sqlite"
    record = target.with_name("made-from")
    cluster = refresh_cluster.Cluster(config, time.monotonic() + 60)
    routed = visibility.routed_inputs(cluster, config, fd)
    active = routed.active
    data = cluster.get("configmap", routed.name)["data"]
    listed, raw = withdrawal_status.read_list(data)
    digest = hashlib.sha256(raw).hexdigest()
    # A new release can change what the exporter publishes.
    revision = active["revision"]
    spelling = hashlib.sha256(export.SITE.name["en"].encode()).hexdigest()
    inputs = f"{active['bundle_id']} {digest} {revision} {spelling} "
    if keep_current:
        files = target.exists() and record.exists()
        if files and record.read_bytes() == _receipt(inputs, target):
            return
        target.unlink(missing_ok=True)
    bundle = Path(active["bundle_path"])
    sealed = visibility.catalog_bundle(active).condition_metadata
    try:
        count = write_copy(bundle, sealed, listed.ids, plain)
        _check_reader(plain, count)
        part = _compress(plain, target)
    finally:
        plain.unlink(missing_ok=True)
    # In this order, a crash never leaves a file with a wrong record.
    target.unlink(missing_ok=True)
    record.write_bytes(_receipt(inputs, part))
    folder = private_io.open_directory_path(target.parent)
    try:
        part.replace(target)
        os.fsync(folder)
    finally:
        os.close(folder)


def _receipt(inputs: str, archive: Path):
    with archive.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
    return f"{inputs}{digest}\n".encode("ascii")


def _check_reader(plain: Path, count: int):
    """Run the saved reader on the exact file about to be compressed."""
    program = repository_root() / "skills/ckan-catalog/previous/catalog.py"

    def read(*args: str):
        result = subprocess.check_output(
            [sys.executable, "-I", "-B", program, *args, "--json"],
            cwd=plain.parent,
            stdin=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=30,
        )
        return json.loads(result)

    result = read("search", "--limit", "1")
    if result["matched"] != count:
        raise ValueError
    if count:
        [item] = result["items"]
        if read("show", item["ref"])["ref"] != item["ref"]:
            raise ValueError


def _compress(plain: Path, target: Path):
    # Carry the SQLite build time in the gzip header for the catalog page.
    with closing(sqlite3.connect(plain)) as db:
        (built,) = db.execute(
            "SELECT value FROM site WHERE key = 'built'"
        ).fetchone()
    timestamp = int(datetime.fromisoformat(built).timestamp())
    target.parent.mkdir(mode=0o700, exist_ok=True)
    part = target.with_suffix(".part")
    with plain.open("rb") as source, part.open("wb") as output:
        with gzip.GzipFile(
            plain.name, "wb", 6, output, mtime=timestamp
        ) as packed:
            shutil.copyfileobj(source, packed, 1 << 20)
        # Closing gzip writes the trailer. Sync it with the rest of the file.
        output.flush()
        os.fsync(output.fileno())
    return part

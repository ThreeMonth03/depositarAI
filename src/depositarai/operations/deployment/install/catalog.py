"""Build the first catalog on this machine, in the running index.

The nightly refresh uses the same functions. A build takes hours, and it can
stop at any time: each finished batch is in the index, and the folder `build`
says what is still missing.
"""

import http.client
import json
import os
import shutil
import time
from collections import Counter
from collections.abc import Mapping, Sequence
from contextlib import suppress
from pathlib import Path
from tempfile import mkdtemp
from typing import Any

from depositarai.catalog import metadata
from depositarai.catalog.build.identity import RECIPE_VERSION
from depositarai.catalog.build.snapshot import load_source
from depositarai.catalog.choices import CKAN_CHOICES
from depositarai.catalog.condition_projection import choice_labels
from depositarai.catalog.embedding import CATALOG_MANIFEST
from depositarai.catalog.errors import CatalogError
from depositarai.catalog.index_name import catalog_index
from depositarai.conditions.predicates import date_bounds, project_time
from depositarai.operations.catalog import (
    access,
    admin_secret,
    build_index,
    build_inputs,
    build_records,
)
from depositarai.operations.catalog.chunks import embedding_identity
from depositarai.operations.catalog.transport import OpenSearchClient
from depositarai.operations.deployment.release import refresh_binding
from depositarai.operations.metadata_sync import visibility
from depositarai.operations.metadata_sync.options import SyncPolicy
from depositarai.operations.metadata_sync.scan_pair import Reconciliation
from depositarai.operations.metadata_sync.storage import CatalogTarget
from depositarai.operations.metadata_sync.sync import sync
from depositarai.site import _DATES, SITE, catalog_source, has_value

RECORD = "catalog.json"
SERVICE = "service.json"
# So often, a long build says how far it is.
REPORT_SECONDS = build_index.MIN_BUILD_SECONDS


def read(root: Path, name: str) -> Any:
    try:
        return build_records.read_record(root, name)
    except FileNotFoundError:
        return None


def download(folder: Path, revision: str, embedding_manifest: str):
    """Copy the metadata of this site once, and return what is known of it."""
    site = os.environ.get("DEPOSITAR_SITE", "")
    source = {"site": site, "recipe": RECIPE_VERSION}
    record = read(folder, RECORD)
    if (
        record
        and record.get("recipe") == RECIPE_VERSION
        and record.get("site") is not None
        and catalog_source(record["site"]) == catalog_source(site)
    ):
        refresh_binding.require_embedding(record, embedding_manifest)
        return record
    _check_public_names()
    print("Copying the metadata of all datasets.", flush=True)
    # A cache that a stopped run or another site left behind isn't used again.
    cache = Path(mkdtemp(dir=folder / "catalog"))
    identity = embedding_identity({CATALOG_MANIFEST: embedding_manifest})
    target = CatalogTarget(cache, RECIPE_VERSION, identity)
    reconciliation = Reconciliation()
    try:
        report = sync(
            target,
            settings=SyncPolicy(force=True, retry_source=True),
            reconciliation=reconciliation,
        )
    except (OSError, ValueError, CatalogError):
        _explain(cache)
        raise
    _show_fields(load_source(report["snapshot_path"]), reconciliation.losses)
    record = {**build_inputs.candidate(report, revision), **source}
    build_records.write_record(folder, RECORD, record, replace=True)
    return record


def _check_public_names():
    """Check the whole site, because the hourly check ignores site.filter."""
    try:
        visibility.public_names(time.monotonic() + visibility.REQUEST_SECONDS)
    except visibility.TooManyNamesError as error:
        print(f"WARNING: {error}", flush=True)
    except (OSError, ValueError, http.client.HTTPException):
        print(
            "WARNING: Could not check package_list. "
            "The hourly check may fail.",
            flush=True,
        )


def _explain(cache: Path):
    """Say what the failed copy has written about itself."""
    for file in cache.glob("runs/*/failure.json"):
        failure = json.loads(file.read_bytes())
        status = failure.get("http_status")
        code = failure["failure_code"] + (f" {status}" if status else "")
        raise ValueError(
            f"the metadata couldn't be copied: {code}. "
            f"{failure['error_description']} The details are in {file}"
        ) from None


def usable_fields(record: Mapping[str, Any]):
    """Return the names of the fields whose value the search can use."""
    _, _, corpus = metadata.clean_package(record, {}, shape_codes=())
    usable = {field for field, value in corpus.items() if value}
    # A condition offers only short plain labels, so no links.
    usable -= {
        choice.name
        for choice in CKAN_CHOICES
        if choice.name in usable
        and not choice_labels(corpus, {}, record, choice)
    }
    if corpus["extent"]["provenance"] == "geometry":
        usable.add("spatial")
    for name in ("start", "end", "created"):
        with suppress(ValueError):
            date_bounds(corpus["temporal"][name])
            usable.add(name + "_time")
    # One date that can't be read makes the whole period unknown.
    if project_time(corpus)["time_status"] == "invalid":
        usable -= {"start_time", "end_time"}
    return usable


def _is_date(value: Any) -> bool:
    try:
        temporal = metadata._normalize_temporal({"start_time": value}, {})
        date_bounds(temporal["start"])
    except ValueError:
        return False
    return True


def _show_fields(
    records: Sequence[Mapping[str, Any]], losses: Mapping[str, set[str]]
):
    """Show whether the paths in the settings lead to something."""
    counts = Counter(field for row in records for field in usable_fields(row))
    # Without descriptions, the search knows almost only the titles.
    for field, paths in {"notes": "notes", **SITE.fields}.items():
        count = counts[field]
        line = f"{count:,} of {len(records):,} datasets have a usable value"
        if not count:
            path = paths if isinstance(paths, str) else f"site.fields.{field}"
            print(f"WARNING: {line} at `{path}`. Is this path right?")
        else:
            print(f"{field}: {line}.")
        if field in _DATES:
            found = [v for row in records if has_value(v := row.get(field))]
            if wrong := sum(not _is_date(value) for value in found):
                print(
                    f"WARNING: {field}: The search can't read {wrong:,} of "
                    f"{len(found):,} dates. "
                    "It reads 2015, 2015-03 and 2015-03-01."
                )
    show_losses(records, losses)


def show_losses(
    records: Sequence[Mapping[str, Any]], losses: Mapping[str, set[str]]
):
    stop = False
    for field in SITE.fields:
        missing = [
            row for row in records if field in losses.get(row["id"], ())
        ]
        line = f"{field}: {len(missing):,} of {len(records):,} lost a value."
        if missing:
            example = f"{SITE.address}/dataset/{missing[0]['id']}"
            print(f"WARNING: {line} Example: {example}")
        else:
            print(line)
        if field == "title" and len(missing) > len(records) // 2:
            stop = True
    if stop:
        raise ValueError(
            "site.fields.title removed the title of more than half "
            "the datasets."
        )


def build(
    folder: Path,
    record: Mapping[str, Any],
    peers: tuple[str, str],
    embedding: Mapping[str, Any],
    installed_bundle_id: str | None = None,
):
    """Fill the index, or go on with it, and create its read-only user.

    :param peers: the addresses of the index and of the embedding
    :param embedding: the image and the settings that compute the vectors
    :param installed_bundle_id: ID of the catalog whose index must be kept.
    """
    work = folder / "build" / record["bundle_id"]
    work.mkdir(mode=0o700, exist_ok=True)
    service = build_inputs.service(
        record,
        active=None,
        state=work,
        password=folder / "private/index-admin",
        ca=folder / "private/index-ca/root-ca.pem",
        embedding=embedding,
        peers=peers,
    )
    index = catalog_index(record["bundle_id"])
    if not _clean_up_and_check_index_reuse(
        service, work, index, installed_bundle_id == record["bundle_id"]
    ):
        shutil.rmtree(work)
        work.mkdir(mode=0o700)
        build_records.write_record(work, SERVICE, service, replace=True)
    context = build_inputs.service_context(
        read(work, SERVICE), expected_recipe_version=RECIPE_VERSION
    )
    try:
        build_index._direct_gate(context)
    except (OSError, ValueError):
        (work / build_index.COMPLETION).unlink(missing_ok=True)
        _fill(context, record)
    access.provision_access(_client(service), context["bundle"], index, work)


def _client(service: Mapping[str, Any], **options: Any):
    admin, ca = admin_secret.materials({"service": service})
    return OpenSearchClient(service["index_peer"], ca, admin, **options)


def _clean_up_and_check_index_reuse(
    service: Mapping[str, Any], work: Path, index: str, is_installed: bool
):
    """Remove stale access and delete an index that cannot be reused."""
    status, _ = _client(service).request("GET", f"/{index}", None)
    password, binding = work / access.SECRET_NAME, work / access.BINDING_NAME
    files = [work / SERVICE]
    if is_installed:
        files += [work / build_index.COMPLETION, password, binding]
    if status != 404 and not all(file.exists() for file in files):
        raise ValueError(
            f"The index {index} is there, but {work} doesn't have all files "
            "about it. Nothing was changed."
        )
    # Until the binding is whole, it has two names.
    whole = binding.exists() and binding.stat().st_nlink == 1
    if password.exists() and (status == 404 or not whole):
        # This user comes from a run that broke off, or its index is lost.
        access.remove_user(_client(service), index)
        # The password goes last, because it says that this isn't done.
        binding.unlink(missing_ok=True)
        password.unlink()
    if status == 404:
        return False
    same = read(work, SERVICE) == service
    if is_installed or same or build_index._blocked(_client(service), index):
        return True
    # Vectors of two images don't belong into one index.
    client = _client(service, retired_index=index)
    status, _ = client.request("DELETE", f"/{index}", None)
    if status not in {200, 404}:
        raise ValueError(f"catalog_index_deletion_failed: HTTP {status}")
    return False


def _fill(context: Mapping[str, Any], record: Mapping[str, Any]):
    print(
        f"Computing {record['chunks']:,} vectors for {record['documents']:,} "
        "datasets. If you stop this command, start it again to go on.",
        flush=True,
    )
    while True:
        result = build_index.build(context, wall_seconds=REPORT_SECONDS)
        if result["status"] == "vectors-complete":
            return
        print(f"{result['done_count']:,} datasets are done.", flush=True)

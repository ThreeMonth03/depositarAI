"""Build the first catalog on this machine, in the running index.

The nightly refresh uses the same functions. A build takes hours, and it can
stop at any time: each finished batch is in the index, and the folder `build`
says what is still missing.
"""

import json
import os
import shutil
from pathlib import Path
from tempfile import mkdtemp
from typing import Any

from depositarai.catalog.build.identity import RECIPE_VERSION
from depositarai.catalog.build.snapshot import load_source
from depositarai.catalog.embedding import CATALOG_MANIFEST
from depositarai.catalog.errors import CatalogError
from depositarai.catalog.index_name import catalog_index
from depositarai.operations.catalog import (
    access,
    backend,
    connection,
    execution,
    vectors,
)
from depositarai.operations.catalog.chunks import embedding_identity
from depositarai.operations.catalog.transport import OpenSearchClient
from depositarai.operations.metadata_sync.storage import CatalogTarget
from depositarai.operations.metadata_sync.sync import sync
from depositarai.site import SITE

RECORD = "catalog.json"
SERVICE = "service.json"
# So often, a long build says how far it is.
REPORT_SECONDS = vectors.MIN_BUILD_SECONDS


def read(root, name) -> Any:
    try:
        return execution.read_record(root, name)
    except FileNotFoundError:
        return None


def download(folder, revision, embedding_manifest):
    """Copy the metadata of this site once, and return what is known of it."""
    site = os.environ.get("DEPOSITAR_SITE", "")
    source = {"site": site, "recipe": RECIPE_VERSION}
    record = read(folder, RECORD)
    if record and source.items() <= record.items():
        return record
    print("Copying the metadata of all datasets.", flush=True)
    # A cache that a stopped run or another site left behind isn't used again.
    cache = Path(mkdtemp(dir=folder / "catalog"))
    identity = embedding_identity({CATALOG_MANIFEST: embedding_manifest})
    target = CatalogTarget(cache, RECIPE_VERSION, identity)
    try:
        report = sync(target, force=True, retry_source=True)
    except (OSError, ValueError, CatalogError):
        _explain(cache)
        raise
    _show_fields(load_source(report["snapshot_path"]))
    record = {**backend.candidate(report, revision), **source}
    execution.write_record(folder, RECORD, record, replace=True)
    return record


def _explain(cache):
    """Say what the failed copy has written about itself."""
    for file in cache.glob("runs/*/failure.json"):
        failure = json.loads(file.read_bytes())
        status = failure.get("http_status")
        code = failure["failure_code"] + (f" {status}" if status else "")
        raise ValueError(
            f"the metadata couldn't be copied: {code}. "
            f"{failure['error_description']} The details are in {file}"
        ) from None


def _show_fields(records):
    """Show whether the paths in the settings lead to something."""
    # Without descriptions, the search knows almost only the titles.
    for field, path in {"notes": "notes", **SITE.fields}.items():
        count = sum(bool(record.get(field)) for record in records)
        line = f"{count:,} of {len(records):,} datasets have a value"
        if not count:
            print(f"WARNING: {line} at `{path}`. Is this path right?")
        else:
            print(f"{field}: {line}.")


def build(folder, record, peers, embedding, searched=None):
    """Fill the index, or go on with it, and create its read-only user.

    :param peers: the addresses of the index and of the embedding
    :param embedding: the image and the settings that compute the vectors
    :param searched: the catalog of the site now. Its index never changes
    """
    work = folder / "build" / record["bundle_id"]
    work.mkdir(mode=0o700, exist_ok=True)
    service = backend.service(
        record,
        active=None,
        state=work,
        password=folder / "private/index-admin",
        ca=folder / "private/index-ca/root-ca.pem",
        embedding=embedding,
        peers=peers,
    )
    index = catalog_index(record["bundle_id"])
    if not _can_go_on(service, work, index, searched == record["bundle_id"]):
        shutil.rmtree(work)
        work.mkdir(mode=0o700)
        execution.write_record(work, SERVICE, service, replace=True)
    context = backend.service_context(
        read(work, SERVICE), expected_recipe_version=RECIPE_VERSION
    )
    try:
        vectors._direct_gate(context)
    except (OSError, ValueError):
        (work / vectors.COMPLETION).unlink(missing_ok=True)
        _fill(context, record)
    access.provision_access(_client(service), context["bundle"], index, work)


def _client(service, **options):
    admin, ca = connection.materials({"service": service})
    return OpenSearchClient(service["index_peer"], ca, admin, **options)


def _can_go_on(service, work, index, searched):
    """Tell whether the index is the one that the work folder describes."""
    status, _ = _client(service).request("GET", f"/{index}", None)
    password, binding = work / access.SECRET_NAME, work / access.BINDING_NAME
    files = [work / SERVICE]
    if searched:
        files += [work / vectors.COMPLETION, password, binding]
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
    if searched or same or vectors._blocked(_client(service), index):
        return True
    # Vectors of two images don't belong into one index.
    client = _client(service, retired_index=index)
    status, _ = client.request("DELETE", f"/{index}", None)
    if status not in {200, 404}:
        raise ValueError(f"catalog_index_deletion_failed: HTTP {status}")
    return False


def _fill(context, record):
    print(
        f"Computing {record['chunks']:,} vectors for {record['documents']:,} "
        "datasets. If you stop this command, start it again to go on.",
        flush=True,
    )
    while True:
        result = vectors.build(context, wall_seconds=REPORT_SECONDS)
        if result["status"] == "vectors-complete":
            return
        print(f"{result['done_count']:,} datasets are done.", flush=True)

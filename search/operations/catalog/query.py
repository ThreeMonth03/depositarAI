"""Prepare query access to one complete private catalog, never activate a site.

The lifecycle caller holds the product lock. This facade owns the catalog lock,
binds transports to the same validated Docker snapshot, and records intent
before any projection/account write. A matching incomplete run can be
abandoned under the same locks after revoking its unsealed query access.
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
import time
import uuid

from search.catalog.inventory import InventorySnapshot
from search.catalog.vectors import VectorProgressSnapshot

from search.operations.catalog import (
    access,
    authority_pages,
    connection,
    execution,
    projection,
    reuse,
    vectors,
)
from search.operations.catalog.policy import RuntimeError
from search.operations.catalog.transport import OpenSearchClient, failure_kind
from search.operations.shared import private_io
from search.operations.shared import phase_timer
from search.operations.shared.source_identity import require_clean_revision
from search.planning import index_filters


MAX_RUNS = 128
MAX_RECORD_BYTES = 32 * 1024
RUN_ID = re.compile(r"[0-9a-f]{32}")
RECORD_TEMP = re.compile(r"\.record-[0-9a-f]{32}")
ARCHIVE_NAME = "query-abandoned"
ABANDONED = "abandoned.json"
RUN_RECEIPTS = {"started.json", "complete.json"}
QUERY_FILES = {access.SECRET_NAME, access.BINDING_NAME, "ready.json"}
PROJECTION_PHASES = {
    "_mapping": "mapping",
    "_bulk": "update",
    "_refresh": "refresh",
    "_search": "verify",
}
VECTOR_FIELDS = {
    "schema_version",
    "status",
    "index",
    "bundle_id",
    "manifest_sha256",
    "document_count",
    "inventory_verified",
    "vector_state_verified",
    "vector_dimension",
    "vector_chunk_count",
    "vectors_sha256",
    "inventory_sha256",
}


def _read(root, name):
    return execution.read_record(root, name)


class _ProjectionRequests:
    """Classify failures before the sealed projection code sanitizes them."""

    def __init__(self, client):
        self.client = client
        self.failure = None

    def request(self, method, path, payload=None, **kwargs):
        phase = PROJECTION_PHASES[path.rsplit("/", 1)[-1]]
        with phase_timer.phase("query_" + phase):
            try:
                return self.client.request(method, path, payload, **kwargs)
            except Exception as error:
                self.failure = (phase, failure_kind(error))
                raise

    def run(self, operation, *args):
        self.failure = None
        try:
            return operation(self, *args)
        except projection.ProjectionError as error:
            if self.failure is not None:
                error.phase, error.transport = self.failure
            raise


def _write(root, name, value, *, replace=False):
    fd = private_io.open_directory(root)
    try:
        private_io.verify_directory(fd, root)
        private_io.write_json(
            fd, name, value, replace=replace, max_bytes=MAX_RECORD_BYTES
        )
        private_io.verify_directory(fd, root)
    finally:
        os.close(fd)


def _identity(context, gate, scan):
    if (
        scan.get("after_state_sha256") != gate["after_state_sha256"]
        or type(scan.get("done_count")) is not int
        or scan["done_count"] != context["plan"]["document_count"]
        or type(scan.get("pending_count")) is not int
        or scan["pending_count"] != 0
        or scan.get("acl_verified") is not True
    ):
        raise RuntimeError("catalog_query_vector_evidence_changed")
    return {
        **execution.catalog_identity(context),
        "kind": "private-opensearch-query",
        "runtime_sha256": gate["runtime_sha256"],
        "recipe_sha256": gate["recipe_sha256"],
        "after_state_sha256": scan["after_state_sha256"],
        "index": scan["index"],
        "document_count": scan["document_count"],
        "inventory_sha256": scan["inventory_sha256"],
        "vectors_sha256": scan["vectors_sha256"],
        "vector_chunk_count": scan["vector_chunk_count"],
        "projection_schema": index_filters.VERSION,
    }


def _reports(identity, scan, reports, bundle):
    """Validate closed, credential-free reports before interpreting old
    receipts."""
    if type(reports) is not dict or set(reports) != {"projection", "access"}:
        raise RuntimeError("catalog_query_report_invalid")
    projected, indexed = (reports[key] for key in ("projection", "access"))
    if type(projected) is not dict or type(indexed) is not dict:
        raise RuntimeError("catalog_query_report_invalid")
    updated = projected.get("projection_updated_count")
    expected_projection = {
        **{key: scan[key] for key in VECTOR_FIELDS},
        "projection_schema": index_filters.VERSION,
        "projection_updated_count": updated,
        "projection_verified": True,
    }
    if (
        type(updated) is not int
        or not 0 <= updated <= identity["document_count"]
        or not projection.same_json(projected, expected_projection)
        or type(indexed.get("created")) is not bool
        or not projection.same_json(
            indexed,
            access._proof(
                bundle,
                identity["index"],
                [
                    {
                        "name": name,
                        "http": status,
                        "expected": status,
                        "passed": True,
                    }
                    for name, status in (
                        ("search_allowed", 200),
                        ("wrong_key", 401),
                        ("write_denied", 403),
                        ("config_denied", 403),
                        ("security_denied", 403),
                        ("mapping_write_denied", 403),
                    )
                ],
                created=indexed.get("created"),
            ),
        )
    ):
        raise RuntimeError("catalog_query_report_invalid")


def _credentials(root, bundle, index):
    fd = private_io.open_directory(root)
    try:
        query = access._local(
            fd, root, access._binding(bundle, index), require_complete=True
        )
        encoded = {
            name: private_io.read_file(fd, name, mode=0o600, max_bytes=4096)
            for name in (access.SECRET_NAME, access.BINDING_NAME)
        }
        private_io.verify_directory(fd, root)
        return (
            query,
            {
                name: hashlib.sha256(raw).hexdigest()
                for name, raw in encoded.items()
            },
        )
    finally:
        os.close(fd)


def _history(
    root, identity, scan, bundle, credential_hashes, *, recovering=False
):
    runs = [path for path in root.iterdir() if path.name != "identity.json"]
    if len(runs) > MAX_RUNS or any(
        RUN_ID.fullmatch(path.name) is None for path in runs
    ):
        raise RuntimeError("catalog_query_history_invalid_or_full")
    completed_runs, pending = 0, []
    for path in runs:
        started, completed, _ = _history_run(path, identity)
        if completed is not None:
            _completed_evidence(completed, started, identity, scan, bundle)
        if completed is None or credential_hashes is None:
            pending.append((path, started, completed))
        elif not projection.same_json(
            completed["credential_sha256"], credential_hashes
        ):
            raise RuntimeError("catalog_query_receipt_changed")
        else:
            completed_runs += 1
    if pending and not recovering:
        raise RuntimeError("catalog_query_recovery_required")
    return completed_runs, pending


def _history_run(path, identity, *, archived=False):
    fd = private_io.open_directory(path)
    try:
        names = set(os.listdir(fd))
        extra = names - RUN_RECEIPTS
        if "started.json" not in names or (extra and not archived):
            raise RuntimeError("catalog_query_recovery_required")
        started = _read(path, "started.json")
        if not projection.same_json(
            started, {"identity": identity, "run_id": path.name}
        ):
            raise RuntimeError("catalog_query_receipt_changed")
        completed = _history_record(path, names, "complete.json")
        private_io.verify_directory(fd, path)
        return started, completed, extra
    finally:
        os.close(fd)


def _history_record(path, names, name):
    if name not in names:
        return None
    value = _read(path, name)
    if type(value) is not dict:
        raise RuntimeError("catalog_query_receipt_changed")
    return value


def _completed_evidence(completed, started, identity, scan, bundle):
    hashes = completed.get("credential_sha256")
    if (
        set(completed) != {"started_sha256", "credential_sha256", "reports"}
        or completed["started_sha256"] != execution.digest_record(started)
        or type(hashes) is not dict
        or set(hashes) != {access.SECRET_NAME, access.BINDING_NAME}
        or any(
            type(value) is not str
            or re.fullmatch(r"[0-9a-f]{64}", value) is None
            for value in hashes.values()
        )
    ):
        raise RuntimeError("catalog_query_receipt_changed")
    _reports(identity, scan, completed["reports"], bundle)


def _abandoned_record(started, completed):
    return {
        "status": "abandoned",
        "started_sha256": execution.digest_record(started),
        "complete_sha256": (
            execution.digest_record(completed)
            if completed is not None
            else None
        ),
    }


def _archived_runs(history, identity, scan, bundle, active_count):
    archive = history.with_name(ARCHIVE_NAME)
    try:
        fd = private_io.open_directory(archive)
    except FileNotFoundError:
        names = []
    else:
        try:
            names = os.listdir(fd)
            private_io.verify_directory(fd, archive)
        finally:
            os.close(fd)
    if active_count + len(names) >= MAX_RUNS or any(
        RUN_ID.fullmatch(name) is None for name in names
    ):
        raise RuntimeError("catalog_query_history_invalid_or_full")
    if set(names).intersection(path.name for path in history.iterdir()):
        raise RuntimeError("catalog_query_receipt_changed")

    unfinished = []
    for name in names:
        path = archive / name
        started, completed, extra = _history_run(path, identity, archived=True)
        if completed is not None:
            _completed_evidence(completed, started, identity, scan, bundle)
        record = _abandoned_record(started, completed)
        if _has_abandonment(path, record, extra):
            continue
        unfinished.append((path, record, next(iter(extra), None)))
    return archive, unfinished


def _has_abandonment(path, record, extra):
    if extra == {ABANDONED}:
        if not projection.same_json(_read(path, ABANDONED), record):
            raise RuntimeError("catalog_query_receipt_changed")
        return True
    if extra and (
        len(extra) != 1 or RECORD_TEMP.fullmatch(next(iter(extra))) is None
    ):
        raise RuntimeError("catalog_query_recovery_required")
    return False


def _remove_abandonment_temp(path, name, record):
    fd = private_io.open_directory(path)
    try:
        encoded = private_io.canonical(record)
        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
        if (
            not stat.S_ISREG(info.st_mode)
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_uid != os.geteuid()
            or info.st_nlink != 1
            or info.st_size > len(encoded)
        ):
            raise RuntimeError("catalog_query_recovery_required")
        if info.st_size and not encoded.startswith(
            private_io.read_file(fd, name, mode=0o600, max_bytes=len(encoded))
        ):
            raise RuntimeError("catalog_query_recovery_required")
        private_io.verify_directory(fd, path)
        os.unlink(name, dir_fd=fd)
        os.fsync(fd)
    finally:
        os.close(fd)


def _finish_abandonment(path, record, temporary=None):
    # Only abandonment writes inside an archived run. The temporary may be
    # empty or partial after a process death. Replace publishes the marker
    # without a window where it and the temporary are hard links.
    if temporary is not None:
        _remove_abandonment_temp(path, temporary, record)
    _write(path, ABANDONED, record, replace=True)


def _archive_run(path, archive, record):
    source_fd = private_io.open_directory(path.parent)
    try:
        archive_fd = private_io.open_directory(archive, create=True)
        try:
            private_io.verify_directory(source_fd, path.parent)
            private_io.verify_directory(archive_fd, archive)
            if path.name in os.listdir(archive_fd):
                raise RuntimeError("catalog_query_receipt_changed")
            # Move the original directory out of the legacy reader's scan
            # before writing the new record format.
            os.rename(
                path.name,
                path.name,
                src_dir_fd=source_fd,
                dst_dir_fd=archive_fd,
            )
            os.fsync(archive_fd)
            os.fsync(source_fd)
        finally:
            os.close(archive_fd)
    finally:
        os.close(source_fd)
    _finish_abandonment(archive / path.name, record)


def _sealed_scan(context, gate, identity):
    """Interpret sealed query identity against the existing vector gate."""
    if type(identity) is not dict:
        raise RuntimeError("catalog_query_identity_changed")
    index = projection.require_index(identity.get("index"))
    count = context["plan"]["document_count"]
    chunks = identity.get("vector_chunk_count")
    vector_digest = identity.get("vectors_sha256")
    inventory_digest = hashlib.sha256(
        private_io.canonical(context["bundle"].expected_inventory_entries)
    ).hexdigest()
    if (
        type(chunks) is not int
        or not count <= chunks <= count * projection.MAX_CHUNKS_PER_DOCUMENT
        or type(vector_digest) is not str
        or re.fullmatch(r"[0-9a-f]{64}", vector_digest) is None
        or identity.get("inventory_sha256") != inventory_digest
    ):
        raise RuntimeError("catalog_query_vector_evidence_changed")
    scan = {
        "schema_version": 1,
        "status": "ready",
        "index": index,
        "bundle_id": context["bundle"].bundle_id,
        "manifest_sha256": context["bundle"].manifest_sha256,
        "document_count": count,
        "inventory_verified": True,
        "vector_state_verified": True,
        "vector_dimension": projection.VECTOR_DIMENSION,
        "vector_chunk_count": chunks,
        "vectors_sha256": vector_digest,
        "inventory_sha256": inventory_digest,
        "acl_verified": True,
        "done_count": count,
        "pending_count": 0,
        "after_state_sha256": gate["after_state_sha256"],
    }
    if not projection.same_json(identity, _identity(context, gate, scan)):
        raise RuntimeError("catalog_query_identity_changed")
    return scan


@phase_timer.timed("query_sealed_authority")
def read_authority(context):
    """Read sealed, complete query authority without HTTP or any state writes.

    The host holds the product/catalog locks and separately verifies actual
    runtime topology, either the strict baseline or a sealed client lease.
    This entry accepts no caller-supplied runtime/query dictionaries as facts.
    Returned credential hashes bind private files; no password is returned.
    """
    if _source_revision_changed(context):
        raise RuntimeError("catalog_query_source_changed")
    try:
        gate, runtime, _images = vectors.read_complete_evidence(context)
        identity, ready, hashes, projected, indexed = _read_sealed_receipts(
            context, gate
        )
    except FileNotFoundError:
        raise RuntimeError("catalog_query_complete_evidence_missing") from None
    if _source_revision_changed(context):
        raise RuntimeError("catalog_query_source_changed")
    return {
        "catalog_identity": _authority_identity(
            context, identity, runtime, projected, indexed
        ),
        "runtime": runtime,
        "runtime_sha256": execution.digest_record(runtime),
        "query_receipt_sha256": execution.digest_record(ready),
        "credential_sha256": hashes,
        "vector_evidence_sha256": execution.digest_record(gate),
    }


def _source_revision_changed(context):
    return require_clean_revision(
        context["repo"], runner=context["runner"]
    ) != context.get("source_revision", context["plan"]["revision"])


def _read_sealed_receipts(context, gate):
    """Hold both directory descriptors until their paths are verified again."""
    root, history = (
        context["root"] / name for name in ("query-access", "query-operations")
    )
    root_fd, history_fd = private_io.open_directory(root), None
    try:
        history_fd = private_io.open_directory(history)
        sealed = _recheck_sealed_receipts(
            context, gate, root, history, root_fd
        )
        private_io.verify_directory(root_fd, root)
        private_io.verify_directory(history_fd, history)
        return sealed
    finally:
        if history_fd is not None:
            os.close(history_fd)
        os.close(root_fd)


def _recheck_sealed_receipts(context, gate, root, history, root_fd):
    if set(os.listdir(root_fd)) != QUERY_FILES:
        raise RuntimeError("catalog_query_inventory_changed")
    ready = _read_sealed_ready(root)
    identity = ready["identity"]
    scan = _sealed_scan(context, gate, identity)
    if not projection.same_json(_read(history, "identity.json"), identity):
        raise RuntimeError("catalog_query_identity_changed")
    _index, hashes = _credentials(root, context["bundle"], identity["index"])
    complete = _read_sealed_complete(
        context, history, identity, scan, hashes, ready
    )
    projected = {
        **complete["reports"]["projection"],
        "projection_updated_count": 0,
    }
    indexed = {**complete["reports"]["access"], "created": False}
    _index, final_hashes = _credentials(
        root, context["bundle"], identity["index"]
    )
    if (
        hashes != final_hashes
        or not projection.same_json(_read(root, "ready.json"), ready)
        or set(os.listdir(root_fd)) != QUERY_FILES
    ):
        raise RuntimeError("catalog_query_receipt_changed")
    return identity, ready, hashes, projected, indexed


def _read_sealed_ready(root):
    ready = _read(root, "ready.json")
    if (
        type(ready) is not dict
        or set(ready) != {"identity", "run_id", "complete_sha256"}
        or type(ready["run_id"]) is not str
        or RUN_ID.fullmatch(ready["run_id"]) is None
    ):
        raise RuntimeError("catalog_query_receipt_changed")
    return ready


def _read_sealed_complete(context, history, identity, scan, hashes, ready):
    completed_runs, _ = _history(
        history, identity, scan, context["bundle"], hashes
    )
    return _require_ready_receipt(history, identity, ready, completed_runs)


def _authority_identity(context, identity, runtime, projected, indexed):
    return {
        **(
            {"catalog_revision": identity["revision"]}
            if context.get("source_revision", identity["revision"])
            != identity["revision"]
            else {}
        ),
        "catalog_project": identity["project"],
        "catalog_network_id": runtime["network_id"],
        "core_container_ids": {
            role: runtime["container_ids"][role]
            for role in ("fess-search", "opensearch-search")
        },
        "bundle_id": identity["bundle_id"],
        "manifest_sha256": identity["manifest_sha256"],
        "physical_index": identity["index"],
        "projection_sha256": execution.digest_record(projected),
        "access_sha256": execution.digest_record(indexed),
    }


@phase_timer.timed("query_projection")
def _vectors_and_projection(client, bundle, index):
    """Return the verify_vectors and verify_projection reports from one scan.

    A projected scan checks every field the vector scan checks, so reading
    every document once proves both. This stays out of projection.py: that
    file is a catalog recipe input compared byte for byte, and any edit there
    makes every staged catalog incompatible with the new revision.
    """
    projection._bundle(bundle)
    projection.require_index(index)
    max_url_length = max(len(row["url"]) for row in bundle.documents)
    mapping = {"projected": True, "max_url_length": max_url_length}
    projection._mapping(client, index, **mapping)
    _rows, chunks, digest = projection._inventory(
        client, bundle, index, projected=True
    )
    projection._mapping(client, index, **mapping)
    entries = bundle.expected_inventory_entries
    state = VectorProgressSnapshot(
        InventorySnapshot(entries), done_entries=entries, pending_entries=()
    )
    vectors = {
        **projection._vector_report(bundle, index, chunks, digest),
        "acl_verified": True,
        "done_count": state.inventory.count,
        "pending_count": 0,
        "after_state_sha256": state.sha256,
    }
    return vectors, projection._report(bundle, index, chunks, digest, 0)


def _check_authority_deadline(deadline):
    if deadline is not None and time.monotonic() >= deadline:
        raise RuntimeError("catalog_query_authority_deadline_exceeded")


@phase_timer.timed("query_transport_setup")
def _authority_client(
    context, peers, opensearch_factory, deadline, *, materials=None
):
    admin, ca = (
        connection.materials(context) if materials is None else materials
    )
    _check_authority_deadline(deadline)
    options = {} if deadline is None else {"deadline": deadline}
    return opensearch_factory(peers["opensearch-search"], ca, admin, **options)


@phase_timer.timed("query_permissions")
def _verify_access(client, bundle, index, root):
    return access.verify_access(client, bundle, index, root)


@phase_timer.timed("query_projection")
def _verify_projection(client, bundle, index):
    return projection.verify_projection(client, bundle, index)


def verify_live_access(
    context,
    authority,
    snapshot,
    *,
    deadline,
    opensearch_factory=OpenSearchClient,
):
    """Recheck live permissions against sealed authority and a host snapshot.

    The caller holds this catalog's lock and has just verified the runtime
    and full projection. This check repeats the credential and permission
    probes without reading the whole index again.
    """
    _check_authority_deadline(deadline)
    peers = connection.snapshot_peers(context, authority["runtime"], snapshot)
    client = _authority_client(context, peers, opensearch_factory, deadline)
    root = context["root"] / "query-access"
    catalog = authority["catalog_identity"]
    bundle, index = context["bundle"], catalog["physical_index"]
    indexed = _verify_access(client, bundle, index, root)
    if execution.digest_record(indexed) != catalog["access_sha256"]:
        raise RuntimeError("catalog_query_permissions_or_projection_changed")
    _index_password, hashes = _credentials(root, bundle, index)
    if hashes != authority["credential_sha256"]:
        raise RuntimeError("catalog_query_secret_changed")
    _check_authority_deadline(deadline)


def _preflight_query_access(client, context, authority):
    bundle = context["bundle"]
    index = authority["catalog_identity"]["physical_index"]
    password, hashes = _credentials(
        context["root"] / "query-access", bundle, index
    )
    if hashes != authority["credential_sha256"]:
        raise RuntimeError("catalog_query_secret_changed")
    access._verify_remote(access._remote(client), index)
    status, body = access._request(
        client,
        "POST",
        f"/{index}/_search",
        {"size": 0, "track_total_hits": True, "query": {"match_all": {}}},
        username=access.USER,
        password=password,
    )
    if status != 200:
        raise RuntimeError("catalog_query_read_probe_failed")
    projection.require_complete_shards(body)
    if (
        body.get("timed_out") is not False
        or body.get("terminated_early", False) is not False
        or not _expected_query_hits(body.get("hits"), len(bundle.documents))
    ):
        raise RuntimeError("catalog_query_read_probe_failed")


def _expected_query_hits(hits, count):
    return (
        type(hits) is dict
        and projection.same_json(
            hits.get("total"), {"value": count, "relation": "eq"}
        )
        and hits.get("hits") == []
    )


def verify_preflight(
    context, *, observe_runtime, deadline, opensearch_factory=OpenSearchClient
):
    """Verify the staged catalog with read requests before a planned outage."""
    _check_authority_deadline(deadline)
    authority = read_authority(context)
    peers = connection.snapshot_peers(
        context, authority["runtime"], observe_runtime(context)
    )
    client = _authority_client(context, peers, opensearch_factory, deadline)
    _, projected = _verify_projection_evidence(context, authority, client)
    _require_projection_digest(projected, authority["catalog_identity"])
    _preflight_query_access(client, context, authority)
    _recheck_authority(context, authority, peers, observe_runtime, deadline)
    return authority


def _verify_projection_evidence(context, authority, client):
    index = authority["catalog_identity"]["physical_index"]
    scan, projected = _vectors_and_projection(client, context["bundle"], index)
    ready = _read(context["root"] / "query-access", "ready.json")
    if type(ready) is not dict:
        raise RuntimeError("catalog_query_receipt_changed")
    if not projection.same_json(
        scan,
        _sealed_scan(
            context,
            vectors.read_complete_evidence(context)[0],
            ready.get("identity"),
        ),
    ):
        raise RuntimeError("catalog_query_vector_evidence_changed")
    return index, projected


def _recheck_authority(context, authority, peers, observe_runtime, deadline):
    if not projection.same_json(
        authority, read_authority(context)
    ) or peers != connection.snapshot_peers(
        context, authority["runtime"], observe_runtime(context)
    ):
        raise RuntimeError("catalog_query_authority_changed")
    _check_authority_deadline(deadline)


@phase_timer.timed("query_authority")
def verify_authority(
    context,
    *,
    observe_runtime,
    opensearch_factory=OpenSearchClient,
    deadline=None,
    verification=None,
):
    """Recheck sealed authority and live read-only behavior under a lock.

    The trusted observer validates the complete Docker snapshot and returns
    its proof, containers and network. All callers recheck live permissions,
    including denied write probes, and runtime identity. The optional
    deployment proof reuses semantic validation only on identical inputs.
    The absolute monotonic deadline also bounds the HTTP transport.
    """
    if not callable(observe_runtime):
        raise RuntimeError("catalog_query_runtime_observer_invalid")
    _check_authority_deadline(deadline)
    authority = read_authority(context)
    snapshot = observe_runtime(context)
    peers = connection.snapshot_peers(context, authority["runtime"], snapshot)

    materials, binding = None, None
    if verification is not None:
        materials = connection.materials(context)
        binding = verification.binding(context, authority, snapshot, materials)
    client = _authority_client(
        context, peers, opensearch_factory, deadline, materials=materials
    )

    def fence():
        _verify_authority_fence(
            context, authority, peers, observe_runtime, binding, verification
        )
        _check_authority_deadline(deadline)

    _verify_with_fallback(
        context, authority, client, verification, binding, fence
    )
    return authority


def _verify_with_fallback(
    context, authority, client, verification, binding, fence
):
    pages = verification.match(binding) if verification is not None else None
    if pages is not None:
        try:
            _verify_live_query(
                context, authority, client, pages, capture=False
            )
        except authority_pages.PagesChanged:
            verification.fallback("scan_changed")
        else:
            fence()
            if verification.fresh():
                verification.complete(binding, pages, reused=True)
                return

    observed = _verify_live_query(
        context,
        authority,
        client,
        None,
        capture=verification is not None and verification.capturing(),
    )
    fence()
    if verification is not None:
        verification.complete(binding, observed, reused=False)


def _verify_authority_fence(
    context, authority, peers, observe_runtime, binding, verification
):
    current = read_authority(context)
    if not projection.same_json(current, authority):
        raise RuntimeError("catalog_query_authority_changed")
    snapshot = observe_runtime(context)
    if peers != (
        connection.snapshot_peers(context, authority["runtime"], snapshot)
    ):
        raise RuntimeError("catalog_query_authority_changed")
    if verification is not None and binding != verification.binding(
        context, current, snapshot, connection.materials(context)
    ):
        raise RuntimeError("catalog_query_authority_changed")


def _require_projection_digest(projected, catalog):
    if execution.digest_record(projected) != catalog["projection_sha256"]:
        raise RuntimeError("catalog_query_permissions_or_projection_changed")


def _check_query_access(context, authority, client, root):
    catalog = authority["catalog_identity"]
    bundle, index = context["bundle"], catalog["physical_index"]
    indexed = _verify_access(client, bundle, index, root)
    if execution.digest_record(indexed) != catalog["access_sha256"]:
        raise RuntimeError("catalog_query_permissions_or_projection_changed")


def _verify_live_query(context, authority, client, pages, *, capture):
    root = context["root"] / "query-access"
    catalog = authority["catalog_identity"]
    bundle, index = context["bundle"], catalog["physical_index"]
    first = authority_pages.Capture(client) if capture else client
    second = authority_pages.Capture(client) if capture else client
    if pages is None:
        _, projected = _verify_projection_evidence(context, authority, first)
        _require_projection_digest(projected, catalog)
    else:
        authority_pages.recheck(client, pages[0], bundle, index)
    _check_query_access(context, authority, client, root)
    _password, hashes = _credentials(root, bundle, index)
    if hashes != authority["credential_sha256"]:
        raise RuntimeError("catalog_query_secret_changed")
    if pages is None:
        _require_projection_digest(
            _verify_projection(second, bundle, index), catalog
        )
    else:
        authority_pages.recheck(client, pages[1], bundle, index)
    _check_query_access(context, authority, client, root)
    return (first.pages, second.pages) if capture and pages is None else pages


def provision(
    config,
    plan,
    *,
    repo_root,
    runner=None,
    opensearch_factory=OpenSearchClient,
):
    """Provision/verify query access with no API client attachment or host
    ports."""
    context = execution.load_context(
        config, plan, repo_root=repo_root, runner=runner
    )
    with execution.operation_lock(context):
        return _provision(context, opensearch_factory)


def _export_client(
    context,
    opensearch_factory,
    *,
    before,
    runtime,
    images,
    peers,
    admin,
    ca,
    credential_hashes,
    index,
):
    """Recheck the original binding before starting export's HTTP budget."""
    if (
        require_clean_revision(context["repo"], runner=context["runner"])
        != context.get("source_revision", context["plan"]["revision"])
        or before
        != execution.digest_record(execution.require_runtime(context))
        or peers != connection.peers(context, runtime, images)
    ):
        raise RuntimeError("catalog_query_runtime_changed")
    if (admin, ca) != connection.materials(context):
        raise RuntimeError("catalog_query_secret_changed")
    _password, observed_hashes = _credentials(
        context["root"] / "query-access", context["bundle"], index
    )
    if observed_hashes != credential_hashes:
        raise RuntimeError("catalog_query_secret_changed")
    return opensearch_factory(peers["opensearch-search"], ca, admin)


def _provision(context, opensearch_factory):
    with (
        phase_timer.recording() as timings,
        phase_timer.phase("prepare_query"),
    ):
        result = _provision_recorded(context, opensearch_factory)
    return {**result, "phase_timings": timings}


def _provision_recorded(context, opensearch_factory):
    gate = vectors.verify_complete(context)
    runtime, images = execution.require_runtime(context)
    before = execution.digest_record((runtime, images))
    if execution.digest_record(runtime) != gate["runtime_sha256"]:
        raise RuntimeError("catalog_query_runtime_changed")
    peers = connection.peers(context, runtime, images)
    admin, ca = connection.materials(context)
    client = opensearch_factory(peers["opensearch-search"], ca, admin)
    requests = _ProjectionRequests(client)
    scan = requests.run(projection.verify_vectors, context["bundle"])
    identity = _identity(context, gate, scan)
    root, history = _query_directories(context)
    _bind_query_identity(root, history, identity)
    ready, hashes = _read_query_ready(context, root, identity)
    completed_runs, pending = _history(
        history, identity, scan, context["bundle"], hashes, recovering=True
    )
    _require_ready_receipt(history, identity, ready, completed_runs)
    archive, unfinished = _archived_runs(
        history,
        identity,
        scan,
        context["bundle"],
        completed_runs + len(pending),
    )
    # Recheck the peer/security proof before modifying the query evidence.
    if _runtime_changed(
        context, before, runtime, images, peers
    ) or _source_revision_changed(context):
        raise RuntimeError("catalog_query_runtime_changed")
    for path, record, temporary in unfinished:
        _finish_abandonment(path, record, temporary)
    _recover_run(requests, context, root, identity, ready, pending, archive)
    run_id, run_root, started = _publish_intent(history, identity)
    projected, indexed = _run_reports(requests, context, identity, root, ready)

    reports = {"projection": projected, "access": indexed}
    _reports(identity, scan, reports, context["bundle"])
    observed_hashes = _observe_credentials(context, root, identity, hashes)
    after_scan = _verify_final_state(
        requests, context, root, identity, scan, gate, projected, indexed
    )
    if _runtime_changed(
        context, before, runtime, images, peers
    ) or _source_revision_changed(context):
        raise RuntimeError("catalog_query_runtime_changed")
    _recheck_run_state(
        context,
        root,
        history,
        run_root,
        identity,
        started,
        ready,
        observed_hashes,
    )
    _publish_ready(
        context,
        root,
        history,
        run_root,
        run_id,
        identity,
        scan,
        started,
        observed_hashes,
        reports,
        replace=ready is not None,
    )
    export_client = _export_client(
        context,
        opensearch_factory,
        before=before,
        runtime=runtime,
        images=images,
        peers=peers,
        admin=admin,
        ca=ca,
        credential_hashes=observed_hashes,
        index=identity["index"],
    )
    with phase_timer.phase("query_export"):
        cache = reuse.export(
            context, export_client, after_scan, _read(root, "ready.json")
        )
    return {
        **identity,
        "status": "query-ready",
        "run_id": run_id,
        "query_receipt_sha256": execution.digest_record(
            _read(root, "ready.json")
        ),
        "permissions_verified": True,
        "runtime_verified": True,
        "host_cleanup_verified": True,
        "website_started": False,
        "vector_cache": cache,
    }


def _runtime_changed(context, before, runtime, images, peers):
    return before != execution.digest_record(
        execution.require_runtime(context)
    ) or peers != connection.peers(context, runtime, images)


def _query_directories(context):
    root, history = (
        context["root"] / name for name in ("query-access", "query-operations")
    )
    for directory in (root, history):
        os.close(private_io.open_directory(directory, create=True))
    return root, history


def _bind_query_identity(root, history, identity):
    try:
        saved = _read(history, "identity.json")
    except FileNotFoundError:
        if (
            list(root.iterdir())
            or list(history.iterdir())
            or os.path.lexists(history.with_name(ARCHIVE_NAME))
        ):
            raise RuntimeError("catalog_query_orphan_evidence")
        _write(history, "identity.json", identity)
    else:
        if not projection.same_json(saved, identity):
            raise RuntimeError("catalog_query_identity_changed")


def _read_query_ready(context, root, identity):
    """Return the existing ready receipt and credential hashes, if any."""
    try:
        ready = _read_sealed_ready(root)
    except FileNotFoundError:
        return None, None
    if set(path.name for path in root.iterdir()) != QUERY_FILES:
        raise RuntimeError("catalog_query_inventory_changed")
    _query, hashes = _credentials(root, context["bundle"], identity["index"])
    return ready, hashes


def _require_ready_receipt(history, identity, ready, completed_runs):
    if ready is None:
        return None
    path = history / ready["run_id"]
    if completed_runs < 1 or not projection.same_json(
        ready["identity"], identity
    ):
        raise RuntimeError("catalog_query_receipt_changed")
    complete = _read(path, "complete.json")
    if ready["complete_sha256"] != execution.digest_record(complete):
        raise RuntimeError("catalog_query_receipt_changed")
    return complete


def _recover_run(requests, context, root, identity, ready, pending, archive):
    if not pending:
        if ready is None and list(root.iterdir()):
            raise RuntimeError("catalog_query_recovery_required")
        return
    if ready is None:
        unpublished = [
            complete for _, _, complete in pending if complete is not None
        ]
        if len(unpublished) > 1:
            raise RuntimeError("catalog_query_recovery_required")
        with phase_timer.phase("query_revoke"):
            _revoke_access(
                requests.client,
                context["bundle"],
                root,
                identity,
                next(iter(unpublished), None),
            )
        # A lost bulk or refresh reply can leave writes invisible to search.
        # Refresh before reading sequence numbers for the next bulk.
        response = requests.run(
            projection._ok, "POST", "/" + identity["index"] + "/_refresh"
        )
        projection.require_complete_shards(response)
    # Runs begun with existing ready evidence are read-only. Keep that
    # authority and its credentials when abandoning a repeat verification.
    for path, started, completed in pending:
        _archive_run(path, archive, _abandoned_record(started, completed))


def _recovery_password(fd, root, bundle, index):
    names = set(os.listdir(fd))
    if not names:
        return None
    if names == {access.SECRET_NAME, access.BINDING_NAME}:
        return access._local(
            fd, root, access._binding(bundle, index), require_complete=True
        )
    if names != {access.SECRET_NAME}:
        raise RuntimeError("catalog_query_recovery_required")
    raw = private_io.read_file(
        fd, access.SECRET_NAME, mode=0o600, max_bytes=65
    )
    if re.fullmatch(rb"[0-9a-f]{64}\n", raw) is None:
        raise RuntimeError("catalog_query_secret_invalid")
    return raw[:-1].decode("ascii")


def _old_query_status(client, index, password):
    status, _ = access._request(
        client,
        "POST",
        "/" + index + "/_search",
        {"size": 0},
        username=access.USER,
        password=password,
    )
    return status


def _prove_revocable(client, index, password, remote):
    if not any(value is not None for value in remote.values()):
        return
    if password is None:
        raise RuntimeError("catalog_query_recovery_required")
    # A crash can leave any prefix of the three provisioning or deletion
    # calls. Validate each surviving object against the same closed policy.
    defaults = {
        "roles": access.role_definition(index),
        "internalusers": {"backend_roles": []},
        "rolesmapping": {
            "users": [access.USER],
            "backend_roles": [],
            "hosts": [],
        },
    }
    access._verify_remote(
        {
            kind: defaults[kind] if value is None else value
            for kind, value in remote.items()
        },
        index,
    )
    if remote["internalusers"] is not None and _old_query_status(
        client, index, password
    ) not in {200, 403}:
        raise RuntimeError("catalog_query_recovery_required")


def _revoke_access(client, bundle, root, identity, completed):
    """Revoke the journaled credential, retaining it until denial is proved."""
    fd = private_io.open_directory(root)
    try:
        index = identity["index"]
        password = _recovery_password(fd, root, bundle, index)
        if completed is not None and password is not None:
            digest = hashlib.sha256(
                (password + "\n").encode("ascii")
            ).hexdigest()
            if digest != completed["credential_sha256"][access.SECRET_NAME]:
                raise RuntimeError("catalog_query_secret_changed")
        remote = access._remote(client)
        _prove_revocable(client, index, password, remote)
        _delete_query_access(client, index, password, remote)
        _remove_local_access(fd, root, bundle, index, password)
    finally:
        os.close(fd)


def _delete_query_access(client, index, password, remote):
    # Revoke the grant and then the user before removing the role. Read back
    # absence and authentication denial even if a prior DELETE already ran.
    for kind in reversed(access.KINDS):
        if remote[kind] is not None:
            status, _ = access._request(
                client,
                "DELETE",
                access.SECURITY_PATH + kind + "/" + access.USER,
            )
            if status not in {200, 404}:
                raise RuntimeError("catalog_query_recovery_required")
    if any(value is not None for value in access._remote(client).values()) or (
        password is not None
        and _old_query_status(client, index, password) != 401
    ):
        raise RuntimeError("catalog_query_recovery_required")


def _remove_local_access(fd, root, bundle, index, password):
    private_io.verify_directory(fd, root)
    if _recovery_password(fd, root, bundle, index) != password:
        raise RuntimeError("catalog_query_secret_changed")
    # If cleanup is interrupted, a remaining secret can still prove denial.
    for name in (access.BINDING_NAME, access.SECRET_NAME):
        try:
            os.unlink(name, dir_fd=fd)
        except FileNotFoundError:
            pass
        os.fsync(fd)
    private_io.verify_directory(fd, root)


def _publish_intent(history, identity):
    """Create the run directory and durable write intent before any write."""
    run_id = uuid.uuid4().hex
    run_root = history / run_id
    os.close(private_io.open_directory(run_root, create=True))
    started = {"identity": identity, "run_id": run_id}
    _write(run_root, "started.json", started)
    return run_id, run_root, started


@phase_timer.timed("query_provision_or_verify")
def _run_reports(requests, context, identity, root, ready):
    """Provision a first run; a ready repeat only verifies, never writes."""
    if ready is None:
        projected = requests.run(
            projection.provision_projection, context["bundle"]
        )
        indexed = access.provision_access(
            requests.client, context["bundle"], identity["index"], root
        )
    else:
        projected = requests.run(
            projection.verify_projection, context["bundle"], identity["index"]
        )
        indexed = access.verify_access(
            requests.client, context["bundle"], identity["index"], root
        )
    return projected, indexed


def _observe_credentials(context, root, identity, hashes):
    _index_password, observed_hashes = _credentials(
        root, context["bundle"], identity["index"]
    )
    if hashes is not None and hashes != observed_hashes:
        raise RuntimeError("catalog_query_secret_changed")
    return observed_hashes


@phase_timer.timed("query_final_state")
def _verify_final_state(
    requests, context, root, identity, scan, gate, projected, indexed
):
    """Return the vector scan after projection, access and gate recheck."""
    # A valid vector scan alone also permits absent projection fields. Recheck
    # their strict mapping/content and query privilege boundaries before
    # publishing any completion authority.
    final_projection = requests.run(
        projection.verify_projection, context["bundle"], identity["index"]
    )
    final_access = access.verify_access(
        requests.client, context["bundle"], identity["index"], root
    )
    if not projection.same_json(
        final_projection, {**projected, "projection_updated_count": 0}
    ) or not projection.same_json(final_access, {**indexed, "created": False}):
        raise RuntimeError("catalog_query_permissions_or_projection_changed")
    after_scan = requests.run(
        projection.verify_vectors, context["bundle"], identity["index"]
    )
    if not projection.same_json(scan, after_scan) or not projection.same_json(
        gate, vectors.verify_complete(context)
    ):
        raise RuntimeError("catalog_query_vector_evidence_changed")
    return after_scan


def _recheck_run_state(
    context, root, history, run_root, identity, started, ready, observed_hashes
):
    if (
        not projection.same_json(_read(run_root, "started.json"), started)
        or not projection.same_json(_read(history, "identity.json"), identity)
        or ready is not None
        and not projection.same_json(_read(root, "ready.json"), ready)
    ):
        raise RuntimeError("catalog_query_receipt_changed")
    if set(path.name for path in root.iterdir()) != (
        QUERY_FILES if ready is not None else QUERY_FILES - {"ready.json"}
    ):
        raise RuntimeError("catalog_query_inventory_changed")
    _final_index, final_hashes = _credentials(
        root, context["bundle"], identity["index"]
    )
    if final_hashes != observed_hashes:
        raise RuntimeError("catalog_query_secret_changed")


def _publish_ready(
    context,
    root,
    history,
    run_root,
    run_id,
    identity,
    scan,
    started,
    observed_hashes,
    reports,
    *,
    replace,
):
    # Privilege probes and credential readback must agree before completion.
    completed = {
        "started_sha256": execution.digest_record(started),
        "credential_sha256": observed_hashes,
        "reports": reports,
    }
    _write(run_root, "complete.json", completed)
    _history(history, identity, scan, context["bundle"], observed_hashes)
    _write(
        root,
        "ready.json",
        {
            "identity": identity,
            "run_id": run_id,
            "complete_sha256": execution.digest_record(completed),
        },
        replace=replace,
    )

"""Archive old metadata runs while retaining evidence read by the product."""

from contextlib import ExitStack
import os
import re

from search.operations import refresh
from search.operations.deployment import catalog_stop, teardown
from search.operations.deployment.gateway import bindings
from search.operations.deployment.images import build as image_build
from search.operations.metadata import storage, sync
from search.operations.shared import private_io
from search.operations.state import named_operation_receipts

RECENT_RUNS = 16
RUN_ID = re.compile(r"[0-9a-f]{32}")
_CANDIDATES = (
    "candidate.json",
    *(name for name, _ in catalog_stop.ROOT_RECORDS),
)


def summary(store):
    """Report the number of entries subject to the sync limit."""
    try:
        with ExitStack() as stack:
            cache = catalog_stop._open(stack, store.fd, "cache")
            runs = catalog_stop._open(stack, cache, "runs")
            count = len(os.listdir(runs))
    except FileNotFoundError:
        count = 0
    except (OSError, ValueError):
        count = None
    return {"count": count, "limit": sync.MAX_RUNS}


def _bundle(record, cache):
    bundle_id = record.get("bundle_id")
    path = record.get("bundle_path")
    if bundle_id is None and type(path) is str:
        bundle_id = path.removeprefix(str(cache / "bundles") + "/sha256-")
    digest = record.get("manifest_sha256")
    if all(
        type(value) is str and sync.SHA256.fullmatch(value)
        for value in (bundle_id, digest)
    ):
        return bundle_id, digest
    return None


def _run_ids(record, cache):
    ids = [record.get(key) for key in ("run_id", "sync_run")]
    path = record.get("receipt_path")
    if type(path) is str:
        prefix = str(cache / "runs") + "/"
        if path.startswith(prefix) and path.endswith("/result.json"):
            ids.append(path[len(prefix) : -len("/result.json")])
    observation = record.get("source_observation")
    if type(observation) is dict:
        ids.append(observation.get("evidence_run_id"))
    return {
        value
        for value in ids
        if type(value) is str and RUN_ID.fullmatch(value)
    }


def _bound_leases(stack, store, records):
    """Resolve gateway bindings through the catalog identity in each lease."""
    releases = catalog_stop._open(stack, store.fd, "releases")
    slots = catalog_stop._routed(records, set(os.listdir(releases)))
    for name in sorted(slots):
        directory = catalog_stop._open(stack, releases, name)
        lease = image_build._record(directory, "lease.json")
        if type(lease) is not dict or lease.get("release_project") != (
            "depositar-ai-" + name
        ):
            raise storage.SyncError("metadata run release lease is invalid")
        yield lease


def _references(stack, store, cache_fd):
    names = set(os.listdir(store.fd))
    receipts = named_operation_receipts(store).values()
    if bindings.JOURNAL in names or any(
        value["status"] == "started" for value in receipts
    ):
        return None
    records = catalog_stop._binding_records(stack, store, names)
    records += list(_bound_leases(stack, store, records))
    records.extend(store.read(name) for name in _CANDIDATES if name in names)
    records.extend(receipts)
    if refresh.SUMMARY in names:
        report = store.read(refresh.SUMMARY)
        records.append(report)
        if type(report.get("last_failure")) is dict:
            records.append(report["last_failure"])
    if "latest.json" in os.listdir(cache_fd):
        latest = storage.read_record(cache_fd, "latest.json")
        records.append(
            {key: latest.get(key) for key in ("run_id", "source_observation")}
        )
    return records


def _run(runs_fd, name, cache):
    """Read one closed run and its sort time. Leave interrupted runs alone."""
    fd = storage.private_directory(runs_fd, name)
    try:
        mtime = os.fstat(fd).st_mtime_ns
        names = os.listdir(fd)
        if "result.json" in names:
            result = storage.read_record(fd, "result.json")
            if type(result) is not dict or result.get("run_id") != name:
                raise storage.SyncError("metadata run result identity changed")
            evidence = (
                _bundle(result, cache),
                result.get("bundle_created") is True,
                _run_ids(result, cache),
            )
        else:
            evidence = (
                (None, False, set()) if "failure.json" in names else None
            )
        return mtime, name, evidence
    finally:
        os.close(fd)


def _oldest_unreferenced(runs, references, cache):
    keep = set().union(*(_run_ids(record, cache) for record in references))
    bundles = {_bundle(record, cache) for record in references} - {None}
    first = {}
    created = set()
    source_ids = {}
    for _, name, evidence in runs:
        if evidence is None:
            keep.add(name)
            continue
        identity, created_bundle, source_ids[name] = evidence
        if identity in bundles:
            # Older bindings only name a bundle. Keep its creation receipt,
            # or its earliest remaining receipt if the bundle was prebuilt.
            first.setdefault(identity, name)
            if created_bundle:
                keep.add(name)
                created.add(identity)
    keep.update(first[identity] for identity in first.keys() - created)
    keep.update({ref for name in keep for ref in source_ids.get(name, ())})
    return [name for _, name, _ in runs[:-RECENT_RUNS] if name not in keep]


def _plan(stack, store, root, cache_fd, runs_fd):
    names = os.listdir(runs_fd)
    required = len(names) - sync.MAX_RUNS + 1
    if required <= 0:
        return []
    references = _references(stack, store, cache_fd)
    if references is None:
        return []
    runs = sorted(
        _run(runs_fd, name, root) for name in names if RUN_ID.fullmatch(name)
    )
    candidates = _oldest_unreferenced(runs, references, root)
    if len(candidates) < required:
        return []
    private_io.verify_directory(cache_fd, root)
    private_io.verify_directory(runs_fd, root / "runs")
    teardown.verify_retired(store, reserve=1)
    return candidates[:required]


def retire(store):
    """Make room for one sync under the product and metadata cache locks."""
    count = summary(store)["count"]
    if count is None or count < sync.MAX_RUNS:
        return {"status": "metadata_runs_kept"}
    with ExitStack() as stack:
        try:
            root, cache_fd, folders = stack.enter_context(
                sync.locked_cache(store.root / "cache")
            )
            runs_fd = folders["runs"]
            names = _plan(stack, store, root, cache_fd, runs_fd)
        except (OSError, ValueError, TypeError, AttributeError):
            return {"status": "refused"}
        if not names:
            return {"status": "metadata_runs_kept"}
        try:
            archive = teardown._retire(
                store,
                # Older operator checkouts only accept existing archive kinds.
                "receipts",
                [(runs_fd, name) for name in names],
                {"metadata_runs": names},
            )
        except teardown.TeardownError:
            return {"status": "refused"}
        return {"status": "metadata_runs_retired", "retired": archive}

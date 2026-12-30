"""Name the release in the record of the nightly refresh.

The record says which catalog the site serves and which commit switched it.
A release checks that nothing else changed it, and then puts in its commit.
"""

import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from depositarai import private_io
from depositarai.catalog import embedding
from depositarai.catalog.build.identity import RECIPE_VERSION
from depositarai.catalog.codec import (
    RecordedEmbeddingIdentity,
    matches_catalog,
)
from depositarai.catalog.errors import BundleError
from depositarai.catalog.manifest import read_bundle_files
from depositarai.catalog.policy import (
    bundle_recipe_version,
    needs_newer_program,
)
from depositarai.operations.deployment.refresh.record import (
    FIRST_SLOTS,
    MAX_BYTES,
    STATE,
    as_owner,
    committed_slot,
    initial_catalog,
    read_record,
)
from depositarai.operations.metadata_sync import storage
from depositarai.operations.shared import source_identity

from .commands import ReleaseError, _require

_ANEW = (
    "make the catalog anew. See "
    "docs/guide/operations/update-the-site.md#make-the-catalog-anew"
)


def active_record(record: Mapping[str, Any]):
    """Return the serving catalog. No switch may be under way."""
    _require(committed_slot(record), "refresh journal active slot")
    return record["active"]


def served_by_refresh(
    root: Path | str, *, seed: Mapping[str, Any] | None = None
):
    """Return the serving catalog, using the first one before refresh."""
    fd = private_io.open_directory(Path(root))
    try:
        record = read_record(fd)
    except FileNotFoundError:
        if seed is None:
            raise
        record = {"active": initial_catalog(seed)}
    finally:
        os.close(fd)
    return active_record(record)


def require_known_model(digest: str):
    """Refuse a model that the search API would refuse when it starts."""
    _require(
        embedding.is_known(digest),
        "identity.embeddingManifest must be "
        f"{embedding.MODEL_DIGEST} (EmbeddingGemma 2) or "
        f"{embedding.R07_MODEL_DIGEST} (r07). If the index was built with "
        f"another model, choose one of these, and {_ANEW}",
    )


def _mismatch(recorded: RecordedEmbeddingIdentity | None, digest: str):
    """Tell another model from another version of the program."""
    built = embedding.ORIGINAL_DIGEST
    if recorded is not None:
        built = getattr(recorded, "model_digest", digest)
    if built == digest:
        reason = (
            "another version of the program has built the index. "
            "Go back to that version, or"
        )
    else:
        reason = (
            f"the index was built with {built}, but "
            f"identity.embeddingManifest is {digest}. "
            "Correct the setting if it is wrong. If it is right,"
        )
    return f"{embedding.CATALOG_MISMATCH}: {reason} {_ANEW}"


def require_embedding(
    catalog: Mapping[str, Any], digest: str, *, replaceable: bool = False
):
    """Check that this version can serve the catalog with this model.

    :param replaceable: the installation makes a new catalog if another
        version has built this one
    """
    try:
        path = storage.real_path(catalog["bundle_path"])
        files = read_bundle_files(path, catalog["manifest"], None)
        _require(
            files.manifest["bundle_id"] == catalog["bundle_id"],
            "active catalog",
        )
    except (BundleError, OSError, KeyError, TypeError, ValueError):
        raise ReleaseError("Check the catalog and its manifest.") from None
    _require(
        replaceable or not needs_newer_program(files.recipe_version),
        "The catalog needs a newer version of the program. Restore the "
        "previous catalog first. See "
        "docs/guide/operations/recovery.md#restore-the-previous-catalog",
    )
    _require(
        matches_catalog(files.embedding_identity, digest),
        _mismatch(files.embedding_identity, digest),
    )


def warn_before_refresh(active: Mapping[str, Any]):
    """Read the serving manifest even if the first catalog is older."""
    if "bundle_path" not in active:
        return
    manifest = storage.bundle_manifest(
        active["bundle_path"],
        active["manifest"],
        ReleaseError("active catalog manifest changed"),
    )
    recipe = bundle_recipe_version(manifest["builder"]["source_sha256"])
    if recipe != RECIPE_VERSION:
        if active.get("slot") in FIRST_SLOTS:
            warning = (
                "The first catalog stays. After the second changed night, "
                "--use-previous can no longer reach it."
            )
        else:
            warning = (
                "After the switch, the refresh needs your approval to "
                "delete the previous catalog with the older recipe."
            )
        print(
            "The catalog recipe changed. The first refresh reads all "
            f"metadata and may need new vectors. {warning} See "
            "docs/guide/operations/update-the-site.md#after-the-first-refresh",
            flush=True,
        )


def target_revision(active: Mapping[str, Any]):
    # The running site commit before the requested release.
    incumbent = os.environ.get("K3S_INCUMBENT_REVISION", "")
    target = source_identity.require_clean_revision(Path.cwd())
    _require(
        target == os.environ.get("K3S_RELEASE_REVISION"),
        "release checkout revision",
    )
    _require(
        re.fullmatch(r"[0-9a-f]{40}", incumbent),
        "missing incumbent refresh revision",
    )
    # If only the journal write failed, Helm already names the target.
    _require(
        incumbent == target or active.get("revision") in (incumbent, target),
        "incumbent refresh binding revision",
    )
    return target


def move_to(root: Path, fd: int, active: Mapping[str, Any], target: str):
    # Helm and the routed API are already verified. On any error keep the
    # timer paused so a retry can finish publishing the binding. The account
    # owns the record, so a damaged one must not hide that the site changed.
    try:
        with as_owner(root):
            private_io.verify_directory(fd, root)
            record = read_record(fd)
            current = active_record(record)
            _require(
                current == active,
                "refresh binding changed during Helm upgrade",
            )
            if current["revision"] != target:
                current["revision"] = target
                private_io.write_json(
                    fd, STATE, record, replace=True, max_bytes=MAX_BYTES
                )
    except (
        OSError,
        ValueError,
        AttributeError,
        LookupError,
        TypeError,
        RuntimeError,
    ) as error:
        raise ReleaseError(
            "Helm upgraded but refresh binding update failed"
        ) from error

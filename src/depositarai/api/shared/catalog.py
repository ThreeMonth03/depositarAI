"""Verify the sealed catalog bundle once per API process.

A release binds one immutable bundle path and manifest digest. Required readers
share a verified read-only copy. A different binding replaces the cached copy.
Optional facet preload can still verify independently without taking the lock.
"""

import threading
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType

from depositarai import eligibility
from depositarai.api.shared import setup_errors
from depositarai.api.shared.identifiers import public_key_index
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.layout import (
    CORPUS_NAME,
    RESOURCE_CONTEXT_NAME,
    SOURCE_NAME,
)
from depositarai.catalog.manifest import verified_rows
from depositarai.catalog.presentation import display_row

from .config import Settings

_bundle_lock = threading.Lock()
_withdrawal_lock = threading.Lock()
_public_key_lock = threading.Lock()
_cached = {}
_readers = {}


def sealed_bundle(settings: Settings):
    # Read the binding once so the cache key and the verified copy agree.
    path, manifest = key = (settings.bundle_path, settings.manifest_sha256)
    with _bundle_lock:
        bundle = _cached.get(key)
        if bundle is None:
            bundle = CatalogBundle.load(
                path,
                expected_manifest_sha256=manifest,
                verify_membership=False,
            )
            _cached.clear()
            _cached[key] = bundle
        return bundle


def read_facet_metadata(settings: Settings):
    """Read verified facet labels independently of the shared bundle lock."""
    # Startup has already verified the binding for public keys. A miss must
    # still allow an independent read without blocking required readers.
    key = (settings.bundle_path, settings.manifest_sha256)
    if (bundle := _cached.get(key)) is not None:
        return bundle.condition_metadata
    return CatalogBundle.load(
        key[0],
        expected_manifest_sha256=key[1],
        verify_membership=False,
    ).condition_metadata


@lru_cache(maxsize=1)
def catalog_display_metadata(path: Path, manifest_sha256: str):
    """Read presentation evidence from the already validated bundle."""
    source = verified_rows(path, manifest_sha256, SOURCE_NAME)
    corpus = verified_rows(path, manifest_sha256, CORPUS_NAME)
    return MappingProxyType(
        {
            row["dataset_id"]: display_row(row, raw)
            for row, raw in zip(corpus, source, strict=True)
        }
    )


@lru_cache(maxsize=1)
def file_texts(path: Path, manifest_sha256: str):
    """Read what the refresh found in the files of each dataset.

    The first question about a file pays for it. It takes about 70 MiB.
    """
    rows = verified_rows(path, manifest_sha256, RESOURCE_CONTEXT_NAME)
    return MappingProxyType(
        {
            row["dataset_id"]: tuple(
                (item["context"], item["index_text"])
                for item in row["resources"]
            )
            for row in rows
            if row["resources"]
        }
    )


@lru_cache(maxsize=1)
def _public_keys(settings: Settings):
    bundle = sealed_bundle(settings)
    rows = verified_rows(
        settings.bundle_path, bundle.manifest_sha256, SOURCE_NAME
    )
    return public_key_index(bundle.documents, rows)


def public_keys(settings: Settings):
    """Index verified catalog identifiers once per release binding."""
    with _public_key_lock:
        return _public_keys(settings)


def withdrawals(settings: Settings):
    """Return the current withdrawal list for this process's binding.

    Without a configured root (tests and development) nothing is withdrawn.
    :raises eligibility.EligibilityError: when a configured list is absent
        or invalid; callers fail closed.
    """
    root = settings.eligibility_root
    if root is None:
        return eligibility.EMPTY
    with _withdrawal_lock:
        reader = _readers.get(root)
        if reader is None:
            reader = _readers[root] = eligibility.Reader(root)
        try:
            with setup_errors.noted("withdrawal list"):
                return reader.current()
        except OSError:
            raise eligibility.EligibilityError(
                "eligibility_unavailable"
            ) from None


def clear():
    """Forget the verified copy; tests use this between fixture catalogs."""
    with _bundle_lock:
        _cached.clear()
    catalog_display_metadata.cache_clear()
    file_texts.cache_clear()
    with _public_key_lock:
        _public_keys.cache_clear()
    with _withdrawal_lock:
        _readers.clear()

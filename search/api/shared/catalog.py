"""Verify the sealed catalog bundle once per API process.

A release binds one immutable bundle path and manifest digest. Required readers
share a verified read-only copy. A different binding replaces the cached copy.
Optional facet preload verifies the same artifacts without taking the lock.
"""

import os
import threading
import unicodedata
from functools import lru_cache
from types import MappingProxyType

from search import eligibility
from search.api.shared.catalog_limits import DISPLAY_STRING_LIMITS
from search.api.shared.identifiers import public_key_index
from search.catalog.bundle import (
    MAX_ARTIFACT_EXPANDED_BYTES,
    BundleError,
    CatalogBundle,
    _read_manifest,
    _secure_gzip_lines,
)
from search.serialization import strict_json

_bundle_lock = threading.Lock()
_withdrawal_lock = threading.Lock()
_public_key_lock = threading.Lock()
_cached = {}
_readers = {}


def _release_catalog(settings):
    # Read the binding once so the cache key and the verified copy agree.
    path, manifest = key = (settings.bundle_path, settings.manifest_sha256)
    with _bundle_lock:
        release = _cached.get(key)
        if release is None:
            bundle = CatalogBundle.load(
                path,
                expected_manifest_sha256=manifest,
                verify_membership=False,
            )
            release = bundle, _title_index(bundle.documents)
            _cached.clear()
            _cached[key] = release
        return release


def sealed_bundle(settings):
    return _release_catalog(settings)[0]


def _normalized_title(title):
    normalized = unicodedata.normalize("NFKC", title).replace("台", "臺")
    return " ".join(normalized.casefold().split())


def _title_index(documents):
    titles = {}
    for row in documents:
        if title := row.get("title"):
            titles.setdefault(_normalized_title(title), []).append(
                row["dataset_id"]
            )
    return titles


def catalog_has_exact_title(settings, title, *, if_unavailable=False):
    """Check a normalized title against eligible records in this release."""
    try:
        _, titles = _release_catalog(settings)
        if keys := titles.get(_normalized_title(title)):
            withdrawn = withdrawals(settings).ids
            return any(key not in withdrawn for key in keys)
    except (BundleError, eligibility.EligibilityError, OSError):
        return if_unavailable
    return False


def read_facet_metadata(settings):
    """Read verified facet labels independently of the shared bundle lock."""
    return CatalogBundle.load(
        settings.bundle_path,
        expected_manifest_sha256=settings.manifest_sha256,
        verify_membership=False,
    ).condition_metadata


def _declared_languages(row):
    languages = row["language"]
    if not isinstance(languages, list):
        return ()
    return tuple(code for code in languages if isinstance(code, str))


def _verified_rows(path, manifest_sha256, path_name):
    """Read metadata rows bound to the same verified manifest."""
    uid = os.geteuid()
    manifest = _read_manifest(path, uid, manifest_sha256)
    artifact = manifest["artifacts"][path_name]
    lines, _ = _secure_gzip_lines(
        path / path_name,
        expected_uid=uid,
        expected_sha256=artifact["sha256"],
        expected_bytes=artifact["bytes"],
        expected_expanded_bytes=artifact["expanded_bytes"],
        expected_records=artifact["records"],
        max_expanded_bytes=MAX_ARTIFACT_EXPANDED_BYTES,
        collect=True,
    )
    return map(strict_json, lines)


def _verified_corpus(path, manifest_sha256):
    return _verified_rows(path, manifest_sha256, "corpus.v2.jsonl.gz")


@lru_cache(maxsize=1)
def catalog_languages(path, manifest_sha256):
    """Read the declared languages from an already validated bundle."""
    return MappingProxyType(
        {
            row["dataset_id"]: _declared_languages(row)
            for row in _verified_corpus(path, manifest_sha256)
        }
    )


def _resource_identity(resource):
    return str(resource.get("id") or "").strip().casefold() or (
        resource.get("name") or "",
        resource.get("url") or "",
    )


def _display_string(value, limit):
    return value if isinstance(value, str) and len(value) <= limit else None


def _display_editions(raw):
    return tuple(
        value
        for field in ("version", "edition")
        if type(value := raw.get(field)) in (str, int)
        and len(str(value)) <= DISPLAY_STRING_LIMITS["list_item"]
    )


def _display_resource(resource, raw):
    return MappingProxyType(
        {
            **resource,
            "file_name": _display_string(
                raw.get("file_name"), DISPLAY_STRING_LIMITS["resource_name"]
            ),
            "edition": _display_editions(raw),
            "alternate_urls": tuple(
                _display_string(
                    raw.get(field), DISPLAY_STRING_LIMITS["resource_url"]
                )
                for field in ("original_url", "ckan_url", "cache_url")
            ),
        }
    )


def _display_row(row, source):
    original = {
        _resource_identity(resource): resource
        for resource in source.get("resources") or ()
    }
    resources = tuple(
        _display_resource(
            resource, original.get(_resource_identity(resource), {})
        )
        for resource in row["resources"]
    )
    return MappingProxyType(
        {
            "remarks": row["remarks"],
            "process_step": row["process_step"],
            "edition": _display_editions(source),
            "resources": resources,
        }
    )


@lru_cache(maxsize=1)
def catalog_display_metadata(path, manifest_sha256):
    """Read presentation evidence from the already validated bundle."""
    source = _verified_rows(path, manifest_sha256, "source.jsonl.gz")
    corpus = _verified_corpus(path, manifest_sha256)
    return MappingProxyType(
        {
            row["dataset_id"]: _display_row(row, raw)
            for row, raw in zip(corpus, source, strict=True)
        }
    )


@lru_cache(maxsize=1)
def _public_keys(settings):
    bundle = sealed_bundle(settings)
    rows = _verified_rows(
        settings.bundle_path, bundle.manifest_sha256, "source.jsonl.gz"
    )
    return public_key_index(bundle.documents, rows)


def public_keys(settings):
    """Index verified catalog identifiers once per release binding."""
    with _public_key_lock:
        return _public_keys(settings)


def withdrawals(settings):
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
            return reader.current()
        except OSError:
            raise eligibility.EligibilityError(
                "eligibility_unavailable"
            ) from None


def clear():
    """Forget the verified copy; tests use this between fixture catalogs."""
    with _bundle_lock:
        _cached.clear()
        catalog_languages.cache_clear()
    catalog_display_metadata.cache_clear()
    with _public_key_lock:
        _public_keys.cache_clear()
    with _withdrawal_lock:
        _readers.clear()

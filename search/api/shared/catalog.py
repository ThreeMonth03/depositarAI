"""Verify the sealed catalog bundle once per API process.

A release binds one immutable bundle path and manifest digest. Loading checks
the manifest and every artifact, which takes seconds for a profiled catalog, so
retrieval, condition labels and readiness share the verified read-only copy.
A different binding replaces the cached copy instead of growing a cache.
"""

import threading

from search.catalog.bundle import CatalogBundle

_lock = threading.Lock()
_cached = {}


def sealed_bundle(settings):
    # Read the binding once so the cache key and the verified copy agree.
    path, manifest = key = (settings.bundle_path, settings.manifest_sha256)
    with _lock:
        bundle = _cached.get(key)
        if bundle is None:
            bundle = CatalogBundle.load(
                path, expected_manifest_sha256=manifest
            )
            _cached.clear()
            _cached[key] = bundle
        return bundle


def clear():
    """Forget the verified copy; tests use this between fixture catalogs."""
    with _lock:
        _cached.clear()

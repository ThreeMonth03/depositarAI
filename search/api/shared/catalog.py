"""Verify the sealed catalog bundle once per API process.

A release binds one immutable bundle path and manifest digest. Loading checks
the manifest and every artifact, which takes seconds for a profiled catalog, so
retrieval, condition labels and readiness share the verified read-only copy.
A different binding replaces the cached copy instead of growing a cache.
"""

import threading

from search import eligibility
from search.catalog.bundle import CatalogBundle

_lock = threading.Lock()
_cached = {}
_readers = {}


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


def withdrawals(settings):
    """Return the current withdrawal list for this process's binding.

    Without a configured root (tests and development) nothing is withdrawn.
    :raises eligibility.EligibilityError: when a configured list is absent
        or invalid; callers fail closed.
    """
    root = settings.eligibility_root
    if root is None:
        return eligibility.EMPTY
    with _lock:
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
    with _lock:
        _cached.clear()
        _readers.clear()

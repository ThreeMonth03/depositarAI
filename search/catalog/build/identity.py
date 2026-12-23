"""Identify the versioned and legacy catalog recipes."""

import hashlib
from pathlib import Path

from search.catalog.policy import MAX_RECIPE_VERSION
from search.catalog.spatial import TABLE_FILES

from . import codec, policy

RECIPE_VERSION = 1
SAMPLE_SHA256 = (
    "cdd3df8db5bccf85528d7d76720d27e6fca345eabff3da525edb53a8207b69de"
)

SOURCE_FILES = tuple(
    sorted(
        (
            "search/__init__.py",
            "search/catalog/__init__.py",
            "search/catalog/policy.py",
            "search/catalog/codec.py",
            "search/catalog/errors.py",
            "search/private_files.py",
            "search/serialization.py",
            "search/catalog/formats.py",
            "search/catalog/metadata.py",
            "search/catalog/resources.py",
            "search/catalog/build/__init__.py",
            "search/catalog/build/__main__.py",
            "search/catalog/build/policy.py",
            "search/catalog/build/normalize.py",
            "search/catalog/regions.py",
            "search/catalog/region_data/places.tsv",
            "search/catalog/geometry_limits.py",
            "search/catalog/spatial.py",
            *TABLE_FILES,
            "search/catalog/build/codec.py",
            "search/catalog/build/storage.py",
            "search/catalog/build/snapshot.py",
            "search/catalog/build/identity.py",
            "search/catalog/build/builder.py",
            "search/catalog/build/cli.py",
        )
    )
)
ROOT = Path(__file__).resolve().parents[3]


def validate_recipe_version(version):
    """Admit the current recipe and the legacy source-identified producer."""
    if version is not None and (
        type(version) is not int
        or not 1 <= version <= MAX_RECIPE_VERSION
        or version != RECIPE_VERSION
    ):
        raise policy.BundleError("catalog recipe version is invalid")


def source_digest() -> str:
    """Hash each producing input, including its relative path, in canonical
    JSON."""
    # A new helper requires an explicit closure review rather than silently
    # disappearing from the source identity.
    actual = {
        path.relative_to(ROOT).as_posix()
        for path in (ROOT / "search/catalog/build").rglob("*.py")
    }
    expected = {
        path
        for path in SOURCE_FILES
        if "/build/" in path and path.endswith(".py")
    }
    if actual != expected:
        raise policy.BundleError("metadata builder source closure mismatch")
    source_bytes = {path: (ROOT / path).read_bytes() for path in SOURCE_FILES}
    digests = {
        path: hashlib.sha256(source_bytes[path]).hexdigest()
        for path in SOURCE_FILES
    }
    return hashlib.sha256(codec.canonical_json(digests)).hexdigest()

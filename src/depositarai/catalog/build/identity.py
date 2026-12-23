"""Identify the versioned and legacy catalog recipes."""

import hashlib
from pathlib import Path

from depositarai.catalog.policy import MAX_RECIPE_VERSION
from depositarai.catalog.spatial import TABLE_FILES

from . import codec, policy

RECIPE_VERSION = 2
SAMPLE_SHA256 = (
    "cdd3df8db5bccf85528d7d76720d27e6fca345eabff3da525edb53a8207b69de"
)

SOURCE_FILES = tuple(
    sorted(
        (
            "src/depositarai/__init__.py",
            "src/depositarai/catalog/__init__.py",
            "src/depositarai/catalog/policy.py",
            "src/depositarai/catalog/codec.py",
            "src/depositarai/catalog/errors.py",
            "src/depositarai/private_files.py",
            "src/depositarai/serialization.py",
            "src/depositarai/site.json",
            "src/depositarai/site.py",
            "src/depositarai/catalog/formats.py",
            "src/depositarai/catalog/metadata.py",
            "src/depositarai/catalog/resources.py",
            "src/depositarai/catalog/build/__init__.py",
            "src/depositarai/catalog/build/__main__.py",
            "src/depositarai/catalog/build/policy.py",
            "src/depositarai/catalog/build/normalize.py",
            "src/depositarai/catalog/regions.py",
            "src/depositarai/catalog/region_data/places.tsv",
            "src/depositarai/catalog/geometry_limits.py",
            "src/depositarai/catalog/spatial.py",
            *TABLE_FILES,
            "src/depositarai/catalog/build/codec.py",
            "src/depositarai/catalog/build/storage.py",
            "src/depositarai/catalog/build/snapshot.py",
            "src/depositarai/catalog/build/identity.py",
            "src/depositarai/catalog/build/builder.py",
            "src/depositarai/catalog/build/cli.py",
        )
    )
)
# A checkout has the package in src/, and an image has it in /app.
PACKAGE = Path(__file__).resolve().parents[2]
PREFIX = "src/depositarai/"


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
        PREFIX + path.relative_to(PACKAGE).as_posix()
        for path in (PACKAGE / "catalog/build").rglob("*.py")
    }
    expected = {
        path
        for path in SOURCE_FILES
        if "/build/" in path and path.endswith(".py")
    }
    if actual != expected:
        raise policy.BundleError("metadata builder source closure mismatch")
    source_bytes = {
        path: (PACKAGE / path.removeprefix(PREFIX)).read_bytes()
        for path in SOURCE_FILES
    }
    digests = {
        path: hashlib.sha256(source_bytes[path]).hexdigest()
        for path in SOURCE_FILES
    }
    return hashlib.sha256(codec.canonical_json(digests)).hexdigest()

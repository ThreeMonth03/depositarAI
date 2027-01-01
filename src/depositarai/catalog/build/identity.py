"""The version of the program that builds a catalog."""

from typing import Optional

from . import policy

# The manifest of each catalog holds the version. Raise it when a catalog
# looks different after a change. CI compares the digest of a small sample.
RECIPE_VERSION = 8
SAMPLE_SHA256 = (
    "f07488a55e38ca2d3f32dfc557b59d4fe76ba7f83615270e69238cda9a1d29ba"
)


def validate_recipe_version(version: Optional[int]) -> None:
    """Refuse a version other than the one that this program writes."""
    if version not in (None, RECIPE_VERSION):
        raise policy.BundleError("catalog recipe version is invalid")

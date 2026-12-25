"""The version of the program that builds a catalog."""

from typing import Optional

from . import policy

# The manifest of each catalog holds the version. Raise it when a catalog
# looks different after a change. CI compares the digest of a small sample.
RECIPE_VERSION = 3
SAMPLE_SHA256 = (
    "7880165646aa9aaa3f7cc437ae209091a9c6d4cf639052f72ef723c407040ad1"
)


def validate_recipe_version(version: Optional[int]) -> None:
    """Refuse a version other than the one that this program writes."""
    if version not in (None, RECIPE_VERSION):
        raise policy.BundleError("catalog recipe version is invalid")

"""The version of the program that builds a catalog."""

from typing import Optional

from . import policy

# The manifest of each catalog holds the version. Raise it when a catalog
# looks different after a change. CI compares the digest of a small sample.
RECIPE_VERSION = 7
SAMPLE_SHA256 = (
    "d1c80513c6d2ff140e2c306fbfd016b9cd4b17d4b17e1aedda5e59d408491212"
)


def validate_recipe_version(version: Optional[int]) -> None:
    """Refuse a version other than the one that this program writes."""
    if version not in (None, RECIPE_VERSION):
        raise policy.BundleError("catalog recipe version is invalid")

"""The version of the program that builds a catalog."""

from typing import Optional

from . import policy

# The manifest of each catalog holds the version. Raise it when a catalog
# looks different after a change. CI compares the digest of a small sample.
RECIPE_VERSION = 6
SAMPLE_SHA256 = (
    "b10c59c9cdf79c86996764b03169dd36044e359fa5765a6101537d72e54391fb"
)


def validate_recipe_version(version: Optional[int]) -> None:
    """Refuse a version other than the one that this program writes."""
    if version not in (None, RECIPE_VERSION):
        raise policy.BundleError("catalog recipe version is invalid")

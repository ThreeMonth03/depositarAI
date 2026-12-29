"""The version of the program that builds a catalog."""

from typing import Optional

from . import policy

# The manifest of each catalog holds the version. Raise it when a catalog
# looks different after a change. CI compares the digest of a small sample.
RECIPE_VERSION = 7
SAMPLE_SHA256 = (
    "f9e116504d72ee33c7d4b1d4cc527e045fff33258df48cec5aa9a820ddb8d7fc"
)


def validate_recipe_version(version: Optional[int]) -> None:
    """Refuse a version other than the one that this program writes."""
    if version not in (None, RECIPE_VERSION):
        raise policy.BundleError("catalog recipe version is invalid")

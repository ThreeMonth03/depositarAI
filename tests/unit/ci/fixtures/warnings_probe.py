"""Emit a first-party deprecation to check the repository's pytest policy."""

import warnings


def test_first_party_deprecation():
    warnings.warn(
        "First-party warning policy probe", DeprecationWarning, stacklevel=1
    )

"""Closed diagnostics for product lifecycle commands.

The CLI reports these codes verbatim; they never carry state bytes, paths or
Docker output.
"""

ERROR_CODES = frozenset(
    {
        "product_invocation_source_changed",
        "product_candidate_invalid",
        "product_candidate_path_invalid",
        "product_candidate_identity_mismatch",
    }
)


class ProductLifecycleError(ValueError):
    """A product lifecycle invariant failed; ``args[0]`` is a closed code."""

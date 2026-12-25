"""Closed diagnostics for product lifecycle commands.

The CLI reports these codes verbatim; they never carry state bytes or paths.
"""

from __future__ import annotations

from typing import Any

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


class MetadataSourceError(ValueError):
    """Fixed operator diagnostics, never body-derived remote error messages."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "source_invalid",
        count_checks: list[dict[str, Any]] | None = None,
        identifier: str | None = None,
        http_status: int | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.count_checks = count_checks
        self.identifier = identifier
        self.http_status = http_status

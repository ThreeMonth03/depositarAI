"""Check the reports of a search, and read the cards of a reply."""

from collections.abc import Mapping
from typing import Any

from depositarai.api.retrieval.results import ValidatedSearch


def validated_report(
    query: str,
    report: Mapping[str, Any],
    *,
    conditions: dict[str, Any] | None = None,
    **options: Any,
):
    """Check a report that `dataset_fixtures.report` made for its catalog.

    `options`, such as `maximum`, go on to the program. Without them, its own
    defaults count.
    """
    return ValidatedSearch.from_report(
        query,
        report,
        conditions={} if conditions is None else conditions,
        manifest_sha256="b" * 64,
        **options,
    )


def ids(reply):
    return [card.dataset_id for card in reply.search.cards]

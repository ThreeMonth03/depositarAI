"""Fit a reply into the size that the website reads."""

from collections.abc import Mapping, Sequence
from typing import Any

from depositarai.api.retrieval.facets import bounded_facets
from depositarai.api.retrieval.schemas import selected_labels
from depositarai.http_server.views import JSONRenderer

from .wire.turn_replies import turn_response_budget, turn_response_limit


def fit_turn_facets(data: dict[str, Any]):
    search = data.get("search") or {}
    if not search.get("facets") and not search.get("alternatives"):
        return
    renderer = JSONRenderer()
    remaining = turn_response_budget(data) - len(renderer.render(data))
    if remaining >= 0:
        return
    # Extra choices must never displace selected labels or card details.
    if search.pop("alternatives", None):
        remaining = turn_response_budget(data) - len(renderer.render(data))
    if remaining >= 0 or not (facets := search.get("facets")):
        return
    del search["facets"]
    hard_room = turn_response_limit(search.get("cards", ())) - len(
        renderer.render(data)
    )
    field_bytes = len(b',"facets":')
    available = remaining + len(renderer.render(facets))
    applied = search["applied_conditions"]
    choices = bounded_facets(facets, applied, available)
    if len(renderer.render(choices)) > available:
        choices = _compact_selected_facets(choices, applied)
    if hard_room >= 0:
        if len(renderer.render(choices)) + field_bytes <= hard_room:
            search["facets"] = choices
        return

    # Even without facets, this reply exceeds the website server limit.
    reserve = min(16 * 1024, len(renderer.render(facets)))
    available = _fit_card_details(search["cards"], available, reserve)
    search["facets"] = bounded_facets(facets, applied, available)


def _compact_selected_facets(
    facets: Mapping[str, Sequence[Mapping[str, Any]]],
    applied: Mapping[str, Any] | None,
):
    """Reuse full selected labels already present in applied conditions."""
    compact = {}
    for field, options in facets.items():
        labels = selected_labels((applied or {}).get(field))
        compact[field] = [
            {
                "selected": labels.index(option["value"]),
                "count": option["count"],
            }
            for option in options
        ]
    return compact


def _fit_card_details(
    cards: Sequence[dict[str, Any]], available: int, reserve: int
):
    """Remove lower-ranked preview details at whole-item boundaries."""
    renderer = JSONRenderer()
    for field in ("resource_context", "resource_formats"):
        for card in reversed(cards):
            values = card[field]
            while values and available < reserve:
                value = values.pop()
                available += len(renderer.render(value)) + bool(values)
            if available >= reserve:
                return available
    return available

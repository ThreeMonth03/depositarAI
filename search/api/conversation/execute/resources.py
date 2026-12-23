"""Attach the resources that match a requested format to search cards."""

import asyncio

from search.catalog.errors import BundleError
from search.eligibility import EligibilityError

from .. import catalog_answers
from ..file_grounding import stated_formats
from ..wire_types import TurnRequest


async def link_resources(settings, request, search, state):
    """Link each card to its files in the one format that the turn names."""
    if not (
        isinstance(request, TurnRequest) and search.cards and state.formats
    ):
        return search
    named = stated_formats(request.query) & set(state.formats.include)
    if len(named) != 1:
        return search
    try:
        matches = await asyncio.to_thread(
            catalog_answers.resource_links,
            settings,
            search.cards,
            named.pop(),
            request.query,
        )
    except (BundleError, EligibilityError, OSError):
        return search
    search.cards = [
        type(card).model_validate(
            {**card.model_dump(), "matched_resources": found}
        )
        if (found := matches.get(card.dataset_id))
        else card
        for card in search.cards
    ]
    return search

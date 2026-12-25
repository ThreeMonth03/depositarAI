"""Attach the resources that match a requested format to search cards."""

import asyncio

from depositarai.api.conversation import catalog_answers
from depositarai.api.conversation.format_wording import stated_formats
from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
)
from depositarai.api.conversation.wire.types import SearchState, TurnRequest
from depositarai.api.retrieval.schemas import RetrievalResponse
from depositarai.api.shared.config import Settings
from depositarai.catalog.errors import BundleError
from depositarai.eligibility import EligibilityError


async def link_resources(
    settings: Settings,
    request: TurnRequest | ConditionEditRequest,
    search: RetrievalResponse,
    state: SearchState,
):
    """Link each card to its files in the one format that the turn names."""
    message = request.message
    if not (message and search.cards and state.formats):
        return search
    named = stated_formats(message) & set(state.formats.include)
    if len(named) != 1:
        return search
    try:
        matches = await asyncio.to_thread(
            catalog_answers.resource_links,
            settings,
            search.cards,
            named.pop(),
            message,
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

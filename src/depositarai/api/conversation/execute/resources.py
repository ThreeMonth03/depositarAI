"""Attach the files that match a reference or format to search cards."""

import asyncio

from depositarai.api.conversation import (
    catalog_records,
)
from depositarai.api.conversation.commit import PlannedSearch
from depositarai.api.conversation.format_wording import stated_formats
from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
)
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.api.retrieval.schemas import RetrievalResponse
from depositarai.api.shared.catalog import filename
from depositarai.api.shared.config import Settings
from depositarai.catalog.errors import BundleError


def _resource_words(
    request: TurnRequest | ConditionEditRequest, planned: PlannedSearch
):
    """A count uses the same words on its first page and after a restore."""
    if count := planned.count_selection:
        return None, count.scope.topic if count.reference else None
    return request.message, request.message if planned.exact_ids else None


async def link_resources(
    settings: Settings,
    request: TurnRequest | ConditionEditRequest,
    search: RetrievalResponse,
    planned: PlannedSearch,
):
    """Link the exact file or the files in the requested format."""
    if not search.cards:
        return search
    state = planned.state
    message, reference = _resource_words(request, planned)
    if reference and filename(reference):
        try:
            matched = await asyncio.to_thread(
                catalog_records.link_stored_files,
                settings,
                search.cards,
                reference,
            )
        except (BundleError, OSError):
            return search
        if matched:
            return search
    if not (state.formats and state.formats.include):
        return search
    named = set(state.formats.include)
    if len(named) > 1:
        named &= stated_formats(message or "")
    if len(named) != 1:
        return search
    try:
        matches = await asyncio.to_thread(
            catalog_records.resource_links,
            settings,
            search.cards,
            named.pop(),
            message or state.topic,
            state.time,
        )
    except (BundleError, OSError):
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

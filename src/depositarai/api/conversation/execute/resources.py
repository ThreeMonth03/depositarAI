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


def _reference(
    request: TurnRequest | ConditionEditRequest, planned: PlannedSearch
):
    if isinstance(request, ConditionEditRequest):
        count = request.count_selection
        if count and count.reference:
            return count.scope.topic
    return request.message if planned.exact_ids else None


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
    message = request.message or state.topic
    reference = _reference(request, planned)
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
        named &= stated_formats(request.message or "")
    if len(named) != 1:
        return search
    try:
        matches = await asyncio.to_thread(
            catalog_records.resource_links,
            settings,
            search.cards,
            named.pop(),
            message,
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

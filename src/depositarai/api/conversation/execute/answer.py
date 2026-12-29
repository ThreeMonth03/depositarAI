"""Finish a reply: a requested version, an order, and what search can show."""

import asyncio
import time
from contextlib import suppress

from depositarai.api.conversation import cues
from depositarai.api.conversation.commit import pack_notices, record_commit
from depositarai.api.conversation.context import TurnContext
from depositarai.api.conversation.wire.notice_codes import coded
from depositarai.api.conversation.wire.public_replies import MESSAGES
from depositarai.api.conversation.wire.turn_plan import CatalogTurnPlan
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.api.retrieval.schemas import RetrievalResponse
from depositarai.api.shared.backend import observe_stage
from depositarai.conditions.query import is_area_preference

from . import card_order
from .search import withdrawn_page
from .version_file import version_answer

FIRST_PAGE_CARDS = 10


async def finish_reply(turn: TurnContext, reply: TurnResponse) -> TurnResponse:
    if not (
        turn.crowded
        or reply.status == "degraded"
        or reply.answer
        or (reply.reason == "catalog_count" and reply.search is None)
    ):
        reply = await _finish_page(turn, reply)
    if (
        reply.status == "ok"
        and reply.search is not None
        and turn.pending_commit is not None
    ):
        action, omitted = turn.pending_commit
        with observe_stage("Commit"):
            record_commit(action, turn.request.state, reply.state, omitted)
    return reply


async def _finish_page(turn: TurnContext, reply: TurnResponse):
    if (
        not turn.settings.literal_search
        and isinstance(turn.request, TurnRequest)
        and not reply.is_catalog_count
    ):
        reply = _with_file_notice(turn.request, reply)
        with suppress(TimeoutError):
            async with asyncio.timeout(turn.deadline - time.monotonic()):
                reply = await version_answer(
                    turn.request, reply, turn.settings
                )
    found = reply.search
    if reply.status != "ok" or found is None:
        return reply
    # A list without a subject stays in the order of its dates.
    if turn.settings.literal_search or found.ranking == "catalog-selection":
        search = card_order.order_as_shown(found, turn.shown_ids)
        reply = reply.model_copy(update={"search": search})
    else:
        reply = await _ordered(turn, reply, found)
    # Reading the version of a file or an area takes time, in which a
    # dataset can be withdrawn.
    if refusal := withdrawn_page(turn, found):
        return turn.count_fallback or refusal
    return reply


def _with_file_notice(request: TurnRequest, reply: TurnResponse):
    """Say that no reply reads the files, instead of a general remark."""
    if (
        not request.state.topic
        or isinstance(reply.plan, CatalogTurnPlan)
        or reply.reason in {"unsafe", "distress"}
        or cues.requests_code(request.query)
        or not cues.asks_file_contents(request.query)
    ):
        return reply
    # The file notice also covers questions about the schema. Keep the
    # value notice on searches that need the rows, even for "算一下".
    notices = list(reply.notices)
    if reply.search is not None and cues.needs_file_rows(request.query):
        notices.append(MESSAGES["value_not_answered"])
    return reply.model_copy(
        update={
            "followup_notice": MESSAGES["file_contents_unavailable"],
            "notices": pack_notices(notices),
        }
    )


async def _ordered(
    turn: TurnContext, reply: TurnResponse, search: RetrievalResponse
):
    request = turn.request
    notices, followup = list(reply.notices), reply.followup_notice
    if query := request.message:
        if cues.version_exclusion(query):
            followup = coded(
                "version_excluded", "已排除目錄中能辨識的這個版本。"
            )
        if (
            MESSAGES["value_not_answered"] in notices
            and not followup
            and cues.asks_direct_value(query)
        ):
            followup = MESSAGES["direct_value_unavailable"]
        if (
            turn.latest_first
            and search.cards
            and not (followup and cues.resource_version(query))
        ):
            search = card_order.order_by_recency(search)
            followup = MESSAGES["recency_order"]
    if is_area_preference(reply.state.place):
        search, missing = await card_order.apply_area_preference(
            search,
            reply,
            turn.retrieval.facets.preferred_area_matches,
            turn.retrieval.facets.metadata,
        )
        notices.extend(missing)
    if followup and MESSAGES["search_unchanged"] in notices:
        # The other notice already explains the message.
        notices.remove(MESSAGES["search_unchanged"])
    search = card_order.order_as_shown(search, turn.shown_ids)
    visible = _comparison_visible_count(query, search) if query else None
    return reply.model_copy(
        update={
            "search": search,
            "notices": pack_notices(notices),
            "followup_notice": followup,
            "comparison_visible_count": visible,
        }
    )


def _comparison_visible_count(query: str, search: RetrievalResponse):
    """Count the cards to show so that each compared name has one.

    Only the first page counts, so "Load more" opens no further cards.
    """
    entities = cues.comparison_entities(query)
    if not entities or search.relevant_count is None:
        return None
    matched = set()
    for index, card in enumerate(search.cards[:FIRST_PAGE_CARDS], 1):
        matched.update(
            cues.matched_comparison_entities(
                entities, card.title, allow_short_names=True
            )
        )
        if len(matched) == len(entities):
            return index if index > (search.relevant_count or 3) else None
    return None

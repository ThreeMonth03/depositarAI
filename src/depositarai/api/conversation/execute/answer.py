"""Finish a reply: a requested version, an order, and what search can show."""

import asyncio
import time

from depositarai.planning.conditions import is_area_preference

from .. import catalog_answers, cues
from ..commit import pack_notices
from ..context import TurnContext
from ..notice_codes import coded
from ..notices import area_label
from ..planner_models import CatalogTurnPlan, TurnPlan
from ..public_replies import MESSAGES
from ..turn_replies import TurnResponse
from ..wire_types import TurnRequest

FIRST_PAGE_CARDS = 10


async def finish_reply(turn: TurnContext, reply: TurnResponse) -> TurnResponse:
    if isinstance(turn.request, TurnRequest):
        reply = _with_file_notice(turn.request, reply)
        try:
            async with asyncio.timeout(turn.deadline - time.monotonic()):
                reply = await catalog_answers.version_answer(
                    turn.request, reply, turn.settings
                )
        except TimeoutError:
            pass
    if reply.status != "ok" or reply.search is None:
        return reply
    # A list is already in its final order.
    listed = reply.search.ranking == "catalog-selection"
    reply = _with_place_label(turn.request, reply)
    if listed:
        return reply
    return await _ordered(turn, reply)


def _with_file_notice(request, reply):
    """Say that no reply reads the files, instead of a general remark."""
    if (
        not request.state.topic
        or isinstance(reply.plan, CatalogTurnPlan)
        or reply.reason == "unsafe"
        or cues.requests_code(request.query)
        or not cues.asks_file_contents(request.query)
    ):
        return reply
    return reply.model_copy(
        update={
            "followup_notice": MESSAGES["file_contents_unavailable"],
            "notices": [
                notice
                for notice in reply.notices
                if notice != MESSAGES["value_not_answered"]
            ],
        }
    )


def _with_place_label(request, reply):
    """Name the area that a message uses or that an edit has changed."""
    place, applied = reply.state.place, reply.search.applied_conditions
    if not isinstance(reply.plan, TurnPlan) or not place:
        return reply
    if not (isinstance(request, TurnRequest) or reply.plan.place):
        return reply
    if is_area_preference(place) or (applied and applied.place):
        label = area_label(place)
        return reply.model_copy(update={"applied_place_label": label})
    return reply


async def _ordered(turn, reply):
    request, search = turn.request, reply.search
    notices, followup = list(reply.notices), reply.followup_notice
    visible = None
    if query := request.message:
        if cues.version_exclusion(query):
            followup = coded(
                "version_excluded", "已排除可從目錄辨識的指定版本。"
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
            search = catalog_answers.order_by_recency(search)
            followup = MESSAGES["recency_order"]
        visible = _comparison_visible_count(query, search)
    if is_area_preference(reply.state.place):
        search, missing = await catalog_answers.publish_area_preference(
            search, reply, turn.retrieval.preferred_area_matches
        )
        notices.extend(missing)
    return reply.model_copy(
        update={
            "search": search,
            "notices": pack_notices(notices),
            "followup_notice": followup,
            "comparison_visible_count": visible,
        }
    )


def _comparison_visible_count(query, search):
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

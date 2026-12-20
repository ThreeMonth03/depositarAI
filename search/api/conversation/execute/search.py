"""Run retrieval and resolve period and catalog browse selections."""

import asyncio
import logging
from dataclasses import replace
from functools import partial

from search.planning.clock import normalize_context
from search.planning.conditions import is_area_preference

from ...retrieval.engine import public_conditions
from ...retrieval.schemas import (
    Conditions,
    RetrievalRequest,
    RetrievalResponse,
    RetrievalText,
)
from ...shared.catalog import catalog_has_exact_title
from .. import cues, extract, periods
from .. import notices as condition_notices
from ..check import files as files_check
from ..check import place as place_check
from ..check import topic as topic_check
from ..commit import replace_plan_topic, with_confirmed_time, without_time
from ..condition_edits import ConditionEditRequest
from ..planner_models import CatalogConditionPlan
from ..public_replies import UNAVAILABLE
from ..translation import needs_translation
from ..wire_types import SearchState, TurnRequest
from .resources import link_resources

LOGGER = logging.getLogger("search.api.conversation.engine")


async def execute_search(
    settings,
    retrieval,
    request,
    request_id,
    session,
    planned,
    committed,
    notices,
    response,
    timing,
    *,
    request_deadline,
    capture_replay,
    exact_ids,
    load_bundle,
    load_withdrawals,
    browse_plan,
    catalog_subject,
):
    plan, state = committed.plan, committed.state
    followup = planned.followup_notice
    file_browse_unverified = planned.file_browse_unverified
    evidence = planned.evidence
    if state.browse:
        result = await _initial_browse(
            settings, request, request_id, committed, notices, response
        )
        if not isinstance(result, tuple):
            return result
        committed, notices = result
        plan, state = committed.plan, committed.state
        file_browse_unverified = True
    retrieval_text = await _retrieval_text(
        request, committed, planned, partial(catalog_has_exact_title, settings)
    )
    plan = _record_translation(plan, planned, retrieval_text)
    omit_dataset = None
    if plan.period_selection:
        selection = await _search_periods(
            settings,
            replace(committed, plan=plan),
            retrieval_text,
            request,
            request_id,
            response,
            notices,
            load_bundle,
            load_withdrawals,
        )
        if selection is not None:
            return selection
        omit_dataset, notices = _period_fallback(plan, request, notices)
    query = RetrievalRequest(
        **retrieval_text.model_dump(),
        top_k=request.top_k,
        conditions=Conditions.model_validate(
            public_conditions(state.model_dump())
        ),
    )
    result = await retrieval.search(
        query,
        request_id,
        session,
        capture_replay=capture_replay,
        request_deadline=request_deadline,
        omit_dataset=omit_dataset,
        literal_query=getattr(request, "query", None),
        exact_ids=exact_ids,
        exclude_version=cues.version_exclusion(request.query)
        if isinstance(request, TurnRequest)
        else None,
    )
    result["context_used"] = normalize_context(
        request.context.model_dump() if request.context else None
    )
    replay = result.pop("rerank_replay", None)
    pinned = result.pop("_pinned_first", None)
    search = RetrievalResponse.model_validate(result)
    search._rerank_replay = replay
    search._pinned_first = pinned
    timing.update({"search_" + k: v for k, v in result["timing_ms"].items()})
    if result["status"] != "ok":
        LOGGER.warning(
            "conversation_failed request_id=%s stage=retrieval_pipeline",
            request_id,
        )
        return response("unavailable", UNAVAILABLE, plan=plan)
    # Keep the ordinary search if planning already lacked catalog evidence.
    browse = None
    if not file_browse_unverified:
        (
            browse,
            file_browse_unverified,
        ) = await _browse_below_relevance(
            settings,
            request,
            request_id,
            plan,
            search,
            state,
            notices,
            response,
            evidence,
            browse_plan,
            catalog_subject,
        )
    if browse:
        return browse
    if file_browse_unverified:
        search.warnings.append("file_browse_verification_unavailable")
    search = await link_resources(
        settings, request, search, plan.resource_target, state
    )
    return response(
        "ok",
        f"找到 {len(search.cards)} 筆資料集。",
        state,
        search,
        notices=notices,
        plan=plan,
        retrieval_text=retrieval_text,
        followup_notice=followup,
    )


def _period_fallback(plan, request, notices):
    position = plan.period_selection.sides[0].position
    if plan.time is not None and position <= len(request.previous_dataset_ids):
        return request.previous_dataset_ids[position - 1], notices
    return None, [*notices, condition_notices.omitted_notice(["指定期別"])]


async def _search_periods(
    settings,
    committed,
    retrieval_text,
    request,
    request_id,
    response,
    notices,
    load_bundle,
    load_withdrawals,
):
    plan, state = committed.plan, committed.state
    anchor = plan.time if plan.action == "new_search" else None
    if anchor is not None and len(plan.period_selection.sides) == 1:
        return None
    bundle = await asyncio.to_thread(load_bundle, settings)
    excluded = load_withdrawals(settings).ids
    selected = await asyncio.to_thread(
        periods.resolve_periods,
        plan.period_selection.sides,
        request.previous_dataset_ids,
        bundle.condition_metadata,
        excluded,
    )
    if not selected:
        return None
    if anchor is not None:
        if selected[1][1].compile() != anchor.compile():
            return None
        plan = without_time(plan)
        state = state.model_copy(update={"time": None})
    if len(selected) == 1:
        key, period = selected[0]
        stated = bundle.condition_metadata[key].get("temporal", {})
        if stated.get("start") and stated.get("end"):
            plan = with_confirmed_time(plan, (period.start, period.end))
        state = SearchState.model_validate(
            {**state.model_dump(), "time": plan.time}
        )
    search = await asyncio.to_thread(
        periods.selected_search,
        settings,
        bundle,
        tuple(key for key, _ in selected),
        state,
        request_id,
        normalize_context(request.context.model_dump())
        if request.context
        else None,
    )
    if search is None:
        return None
    return response(
        "ok",
        f"找到 {len(search.cards)} 筆指定期別的資料集。",
        state,
        search,
        notices=notices,
        plan=plan,
        retrieval_text=retrieval_text,
        comparison_visible_count=len(selected) if len(selected) > 1 else None,
    )


async def _browse_below_relevance(
    settings,
    request,
    request_id,
    plan,
    search,
    state,
    notices,
    response,
    evidence,
    browse_plan,
    catalog_subject,
):
    # Use the normal calibrated ranker on the residual. Without scores
    # or with any above-band match, keep the original relevance search.
    if (
        search.relevant_count != 0
        or not isinstance(request, TurnRequest)
        or plan.resource_target
        or plan.period_selection
        or state.place
        or state.time
        or state.unapplied_time
        or isinstance(plan, CatalogConditionPlan)
    ):
        return None, False
    text = evidence.text if evidence else None
    if not (
        text
        and text.query == request.query
        and text.pending == request.pending
        and text.cue_query == request.query
    ):
        # A failed cue read also needs fresh evidence here.
        text = extract.read_text(request)
    if match := files_check.browse_candidate(
        request, state.topic, text, browse_plan
    ):
        candidate, subjects = match
        verified = await asyncio.to_thread(
            catalog_subject, settings, subjects, partial=True
        )
        if verified is False:
            result = await _browse_results(
                settings,
                request,
                request_id,
                candidate.plan,
                candidate.plan.apply(request.state),
                [*notices, *candidate.notices],
                response,
            )
            if result.status == "ok":
                return result, False
        return None, verified is None
    return None, False


async def _initial_browse(
    settings, request, request_id, committed, notices, response
):
    plan, state = committed.plan, committed.state
    try:
        return await _browse_results(
            settings, request, request_id, plan, state, notices, response
        )
    except periods.BrowseAreaUnavailableError:
        if state.has_map_area or not isinstance(request, TurnRequest):
            return response("unavailable", UNAVAILABLE)
    notices = [
        *notices,
        condition_notices.omitted_notice(
            [place_check.area_omission_label(state.place)]
        ),
    ]
    state = (
        state.with_place(None)
        if place_check.state_area_edit(request)
        else place_check.without_browse_area(state, request.query)
    )
    if state.browse:
        return await _browse_results(
            settings, request, request_id, plan, state, notices, response
        )
    return replace(
        committed, plan=replace_plan_topic(plan, state.topic), state=state
    ), notices


async def _browse_results(
    settings, request, request_id, plan, state, notices, response
):
    search = await asyncio.to_thread(
        periods.browse_search,
        settings,
        request,
        state,
        request_id,
        normalize_context(request.context.model_dump())
        if request.context
        else None,
    )
    if search is None:
        return response("unavailable", UNAVAILABLE)
    return response(
        "ok",
        f"找到 {len(search.cards)} 筆資料集。",
        state,
        search,
        notices=notices,
        plan=plan,
    )


def _record_translation(plan, planned, retrieval_text):
    if planned.translate is None:
        return plan
    return plan.model_copy(update={"topic_zh": retrieval_text.query_zh})


async def _retrieval_text(request, committed, planned, has_title):
    state, plan = committed.state, committed.plan
    titles = topic_check.quoted_titles(getattr(request, "query", "")) + (
        topic_check.quoted_titles(getattr(request, "pending", None) or "")
    )
    replay = isinstance(request, ConditionEditRequest)
    prior_area = (
        request.state.place if replay or plan.action == "refine" else None
    )
    strip_place = partial(
        _strip_rank_places,
        areas=_rank_areas(prior_area, state.place),
        titles=titles,
    )
    if replay:
        previous = request.retrieval_text or RetrievalText(
            query=place_check.state_query(request.state)
        )
        return await _clean_retrieval_text(previous, strip_place, has_title)
    if planned.followup_notice:
        return await _clean_retrieval_text(
            request.previous_search, strip_place, has_title
        )

    topic = committed.retrieval_topic or state.topic
    subject = await _rank_subject(topic, strip_place, has_title)
    query = place_check.state_query(state, topic=subject)
    if planned.calendar and planned.calendar.lunar_fallback_query:
        query = strip_place(planned.calendar.lunar_fallback_query) or query
    chinese, english = await _ranking_forms(
        subject,
        plan.topic_zh,
        planned,
        partial(strip_place, source_subject=subject),
    )
    return RetrievalText(query=query, query_zh=chinese, query_en=english)


async def _ranking_forms(subject, chinese, planned, strip_place):
    english = planned.english
    if planned.translate is None:
        return strip_place(chinese) or None, _english_forms(
            english, strip_place
        )
    if not needs_translation(subject):
        english = await planned.translate(subject)
        return strip_place(chinese) or None, _english_forms(
            english, strip_place
        )

    cleaned = strip_place(chinese)
    if cleaned and cleaned == chinese and not needs_translation(cleaned):
        return cleaned, []
    forms = await planned.translate(subject)
    return (strip_place(forms[0]) or None) if forms else cleaned or None, []


def _english_forms(english, strip_place):
    return list(dict.fromkeys(filter(None, map(strip_place, english))))


def _rank_areas(prior, current):
    """Return the committed areas whose words leave the rank text.

    Only a filter verifies that every candidate lies inside its area. A
    preference ranks datasets anywhere, and its words are the only place
    evidence of an in-area dataset without structured coverage, so they
    stay in every ranking form. A replaced area is stale either way.
    Each area comes with whether it is stale.
    """
    return tuple(
        (area, area != current)
        for area in dict.fromkeys((prior, current))
        if area != current or not is_area_preference(area)
    )


async def _rank_subject(topic, strip_place, has_title):
    subject = strip_place(topic, qualifiers_only=True) or topic
    cleaned = strip_place(subject) or subject
    if cleaned != subject and await asyncio.to_thread(has_title, subject):
        return subject
    return cleaned


def _strip_rank_places(
    topic, areas, titles, *, source_subject=None, qualifiers_only=False
):
    for area, stale in areas:
        topic = place_check.ranking_subject(
            topic,
            area,
            titles,
            source_subject=source_subject,
            qualifiers_only=qualifiers_only,
            stale=stale,
        )
    return topic


async def _clean_retrieval_text(previous, strip_place, has_title):
    query = await _rank_subject(previous.query, strip_place, has_title)
    clean_form = partial(strip_place, source_subject=query)
    return RetrievalText(
        query=query,
        query_zh=clean_form(previous.query_zh) or None,
        query_en=_english_forms(previous.query_en, clean_form),
    )

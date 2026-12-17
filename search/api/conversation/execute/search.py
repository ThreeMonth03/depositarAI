"""Run retrieval and resolve period and catalog browse selections."""

import asyncio
import logging

from search.catalog.query import MAX_QUERY_CHARS
from search.planning.clock import normalize_context

from ...retrieval.engine import executable_conditions, public_conditions
from ...retrieval.schemas import (
    RetrievalRequest,
    RetrievalResponse,
    RetrievalText,
)
from .. import cues, extract, notices as condition_notices, periods
from ..check import files as files_check
from ..commit import with_confirmed_time, without_time
from ..contract import (
    CatalogConditionPlan,
    ConditionEditRequest,
    SearchState,
    TurnRequest,
    UNAVAILABLE,
)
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
    english = planned.english
    followup = planned.followup_notice
    file_browse_unverified = planned.file_browse_unverified
    evidence = planned.evidence
    lunar_query = (
        planned.calendar.lunar_fallback_query if planned.calendar else None
    )
    if state.browse:
        return await _browse_results(
            settings,
            request,
            request_id,
            plan,
            state,
            notices,
            response,
            verify=committed.typed,
        )
    omit_dataset = None
    if plan.period_selection:
        selection = await _search_periods(
            settings,
            plan,
            state,
            request,
            request_id,
            response,
            notices,
            load_bundle,
            load_withdrawals,
        )
        if selection is not None:
            return selection
        position = plan.period_selection.sides[0].position
        if plan.time is not None and position <= len(
            request.previous_dataset_ids
        ):
            omit_dataset = request.previous_dataset_ids[position - 1]
        else:
            notices = [
                *notices,
                condition_notices.omitted_notice(["指定期別"]),
            ]
    retrieval_text = (
        request.previous_search
        if followup
        else _retrieval_text(
            request, state, plan, english, lunar_query=lunar_query
        )
    )
    query = RetrievalRequest(
        **retrieval_text.model_dump(),
        top_k=request.top_k,
        conditions=public_conditions(state.model_dump()),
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
    if result["status"] != "ok" or (
        committed.typed and not _applied_predicate(state, search)
    ):
        LOGGER.warning(
            ("conversation_failed request_id=%s stage=retrieval_pipeline"),
            request_id,
        )
        return response(
            "unavailable",
            UNAVAILABLE,
            plan=plan,
        )
    # Keep the ordinary search if planning already lacked catalog evidence.
    if not (file_browse_unverified or committed.typed):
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


async def _search_periods(
    settings,
    plan,
    state,
    request,
    request_id,
    response,
    notices,
    load_bundle,
    load_withdrawals,
):
    anchored = plan.time is not None and plan.action == "new_search"
    if anchored and len(plan.period_selection.sides) == 1:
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
    if anchored:
        if not selected or selected[1][1].compile() != plan.time.compile():
            return None
        plan = without_time(plan)
        state = state.model_copy(update={"time": None})
    if not selected:
        return None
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
        retrieval_text=_retrieval_text(request, state, plan, ()),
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


async def _browse_results(
    settings,
    request,
    request_id,
    plan,
    state,
    notices,
    response,
    *,
    verify=False,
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
    if search is None or verify and not _applied_predicate(state, search):
        return response("unavailable", UNAVAILABLE)
    return response(
        "ok",
        f"找到 {len(search.cards)} 筆資料集。",
        state,
        search,
        notices=notices,
        plan=plan,
    )


def _applied_predicate(state, reply):
    expected = executable_conditions(public_conditions(state.model_dump()))
    applied = reply.applied_conditions
    return expected == (
        executable_conditions(applied.model_dump()) if applied else {}
    )


def state_query(state):
    if state.unapplied_time:
        suffix = " " + state.unapplied_time.text
        return state.topic[: MAX_QUERY_CHARS - len(suffix)].rstrip() + suffix
    return state.topic


def _retrieval_text(request, state, plan, english, *, lunar_query=None):
    if isinstance(request, ConditionEditRequest):
        # Older sessions have only the committed topic and unresolved time.
        if request.retrieval_text is not None:
            return request.retrieval_text
        state = request.state
    return RetrievalText(
        query=lunar_query or state_query(state),
        query_zh=plan.topic_zh,
        query_en=list(english),
    )

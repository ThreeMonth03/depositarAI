"""Plan against displayed records and resolve catalog follow-ups."""

import asyncio

from search.catalog.errors import BundleError
from search.eligibility import EligibilityError

from ...shared.admission import Busy
from .. import catalog_answers, cues, periods, propose
from ..commit import PreparedTurn
from ..contract import CatalogTurnPlan, PlanRequest, TurnPlan
from ..decisions import PeriodSelection, PeriodSide
from ..translation import needs_translation
from .resources import catalog_answer, catalog_reference


async def plan_shown_record(settings, request, shown, admitted, call):
    records = await asyncio.to_thread(
        catalog_answers.shown_records, settings, request
    )
    focused = next(
        (
            row.rank
            for row in records
            if row.dataset_id == request.focused_dataset_id
        ),
        None,
    )
    planning = PlanRequest(
        query=request.query,
        state=request.state,
        pending=request.pending,
        context=request.context,
        top_k=request.top_k,
        shown_records=records,
        focused_record_rank=focused,
        record_question=request.record_question,
        operation_query=request.query
        if not request.pending and request.map_area is None
        else None,
        **shown,
    )
    started = asyncio.get_running_loop().time()
    output = await propose.first(call, planning.model_dump())
    if isinstance(output, dict) and output.get("action") in (
        "ask_about_identified_record",
        "needs_file_contents",
    ):
        output = propose.read(output, CatalogTurnPlan)
    return (
        output,
        admitted,
        planning,
        asyncio.get_running_loop().time() - started,
        False,
    )


def _needs_search_repair(output, admitted, planning):
    if not admitted[1] or not planning.state.topic or planning.pending:
        return False
    if not isinstance(output, dict) or "operations" in output:
        return False
    query = planning.query
    if (
        planning.record_question
        or periods.adjacent_request(query)
        or periods.refers_to_shown(query, planning.shown_records)
    ):
        return False
    action = output.get("action")
    if action == "clarify":
        return output.get("reason") in {
            "missing_topic",
            "unsupported_condition",
        } and output.get("clarification") in (None, "identifying_detail")
    rank = output.get("record_rank")
    return action in {
        "ask_about_identified_record",
        "needs_file_contents",
    } and not (
        rank is not None
        and all(row.rank != rank for row in planning.shown_records)
        or cues.refers_to_known_item(query)
        or cues.asks_file_contents(query)
    )


async def repair_search(preplanned, call, timeout):
    output, admitted, planning, elapsed, _ = preplanned
    if not _needs_search_repair(output, admitted, planning):
        return preplanned
    start = asyncio.get_running_loop().time()
    payload = planning.model_dump(
        exclude={
            "shown_records",
            "shown_places",
            "shown_periods",
            "focused_record_rank",
            "record_question",
        }
    )
    payload["retry_after"] = "planner_search_repair"
    try:
        candidate = await propose.retry(
            call, payload, timeout, output, timed="conversation_search_repair"
        )
    except (Busy, TimeoutError):
        candidate = output
    candidate = propose.read(candidate)
    if candidate.get("action") in {"new_search", "refine"} or (
        candidate.get("action") == "reject"
        and candidate.get("reason") == "unsafe"
    ):
        output = candidate
    return (
        output,
        admitted,
        planning,
        elapsed + asyncio.get_running_loop().time() - start,
        True,
    )


async def route_shown_record(
    settings, request, preplanned, call, response, *, catalog_evidence
):
    output, _, planning, _, _ = preplanned
    action = output.get("action") if isinstance(output, dict) else None
    decision = (
        CatalogTurnPlan.model_validate(output)
        if action in {"ask_about_identified_record", "needs_file_contents"}
        else None
    )
    question = (
        f"{request.record_question}\n{request.query}"
        if request.record_question
        and decision
        and decision.continue_record_question
        else request.query
    )
    if (
        (adjacent := periods.adjacent_request(question))
        and action != "reject"
        and _is_shown_period_request(question, planning, output, decision)
    ):
        record = periods.adjacent_record(
            question,
            planning.shown_records,
            planning.focused_record_rank,
            decision.record_rank if decision else None,
            request.state.topic,
        )
        if record is not None:
            return await _adjacent_record(
                settings,
                request,
                record,
                question,
                adjacent,
                response,
                catalog_evidence,
            )
        if planning.shown_records:
            return catalog_reference(
                request,
                CatalogTurnPlan(
                    action="ask_about_identified_record", record_rank=None
                ),
                response,
            )
    if decision is not None:
        explicit = periods.addressed_ranks(question, planning.shown_records)
        if explicit and explicit != {decision.record_rank}:
            return catalog_reference(request, decision, response)
        return await catalog_answer(
            settings, request, decision, planning.shown_records, call, response
        )
    return None


async def _adjacent_record(
    settings, request, record, question, adjacent, response, catalog_evidence
):
    decision = CatalogTurnPlan(
        action="ask_about_identified_record", record_rank=record.rank
    )
    try:
        evidence = await asyncio.to_thread(
            catalog_answers.evidence,
            settings,
            record.dataset_id,
            question,
        )
        metadata = await catalog_evidence(
            settings, request.previous_dataset_ids
        )
    except (BundleError, EligibilityError, OSError):
        evidence = None
    if evidence is None or record.dataset_id not in metadata:
        return catalog_reference(request, decision, response)
    _, _, _, resources = evidence
    offset, unit, comparison = adjacent
    anchor, target, matching = periods.adjacent_period(
        question,
        resources,
        metadata[record.dataset_id],
        metadata.values(),
        offset,
        unit,
    )
    if not catalog_answers.still_eligible(settings, record.dataset_id):
        return catalog_reference(request, decision, response)
    english = needs_translation(question)
    if matching:
        text, links = catalog_answers.render_period_answer(
            evidence, matching, english
        )
        return response(
            "ok",
            text,
            reason="catalog_metadata",
            plan=decision,
            catalog_record_id=record.dataset_id,
            catalog_sources=links,
        )
    if target is None:
        return response(
            "clarification_required",
            "Which period should I search for?"
            if english
            else "你想查哪一段期間？",
            reason="ambiguous_time",
        )
    return _adjacent_search(
        record, anchor, target, offset, comparison, request, english
    )


def _is_shown_period_request(question, planning, output, decision):
    if cues.requests_file_rows(question):
        return False
    return (
        decision is not None
        or isinstance(output, dict)
        and output.get("period_selection") is not None
        or periods.refers_to_shown(question, planning.shown_records)
    )


def _adjacent_search(
    record, anchor, target, offset, comparison, request, english
):
    side = PeriodSide(position=record.rank, offset=offset)
    sides = (
        [PeriodSide(position=record.rank, offset=0), side]
        if comparison
        else [side]
    )
    selection = PeriodSelection(text=request.query[:256], sides=sides)
    plan = TurnPlan(
        action="new_search",
        topic=periods.period_topic(record.title, anchor),
        time_op="set",
        time=target,
        formats="clear",
        extensions="clear",
        reason="none",
        period_selection=selection,
    )
    notice = (
        "The displayed dataset has no resource for that period. "
        "Other datasets were searched."
        if english
        else "目前顯示的資料集沒有該期資源，已搜尋其他資料集。"
    )
    return PreparedTurn(plan=plan, notices=(notice,), switch_topic=True)

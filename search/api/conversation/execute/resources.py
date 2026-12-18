"""Answer from catalog resources and attach matching links to search cards."""

import asyncio

from search.catalog.errors import BundleError
from search.eligibility import EligibilityError
from search.planning.clock import normalize_context

from .. import catalog_answers, propose
from ..file_grounding import stated_formats
from ..planner_models import ResourceTarget
from ..public_replies import MESSAGES
from ..translation import needs_translation
from ..wire_types import TurnRequest


def _catalog_file_contents(decision, response):
    return response(
        "rejected",
        MESSAGES["file_contents_unavailable"],
        reason="file_contents_unavailable",
        plan=decision,
        catalog_sources=(),
    )


def catalog_reference(request, decision, response):
    text = (
        "Which displayed dataset do you mean? Please give its number or name."
        if needs_translation(request.query)
        else "你指的是哪一筆已顯示的資料集？請提供卡片序號或名稱。"
    )
    return response(
        "clarification_required",
        text,
        reason="catalog_reference",
        plan=decision,
        catalog_sources=(),
    )


async def catalog_answer(settings, request, decision, records, call, response):
    if decision.action == "needs_file_contents":
        return _catalog_file_contents(decision, response)
    record = next(
        (row for row in records if row.rank == decision.record_rank), None
    )
    if record is None:
        return catalog_reference(request, decision, response)
    question = (
        f"{request.record_question}\n{request.query}"
        if request.record_question and decision.continue_record_question
        else request.query
    )
    try:
        evidence = await asyncio.to_thread(
            catalog_answers.evidence,
            settings,
            record.dataset_id,
            question,
        )
    except (BundleError, EligibilityError, OSError):
        evidence = None
    if evidence is None:
        return catalog_reference(request, decision, response)
    return await _answer_from_resources(
        settings, request, decision, record, evidence, question, call, response
    )


async def _answer_from_resources(
    settings, request, decision, record, evidence, question, call, response
):
    _, _, offered, resources = evidence
    clock = normalize_context(
        request.context.model_dump() if request.context else None
    )
    output = {}
    if offered:
        output = await call(
            "conversation_catalog_answer",
            catalog_answers.answer_payload(
                question,
                offered,
                len(resources),
                clock["reference_date"] if clock else None,
            ),
            propose.PLAN_TIMEOUT_S,
        )
    if not catalog_answers.still_eligible(settings, record.dataset_id):
        return catalog_reference(request, decision, response)
    status, text, links = catalog_answers.render_answer(
        output,
        evidence,
        question,
        needs_translation(request.query),
    )
    if status == "needs_file_contents":
        return _catalog_file_contents(decision, response)
    ambiguous = status == "ambiguous_file"
    if (
        ambiguous
        and len(request.previous_dataset_ids) > 1
        and not request.focused_dataset_id
    ):
        return catalog_reference(request, decision, response)
    return response(
        "clarification_required" if ambiguous else "ok",
        text,
        reason="catalog_reference" if ambiguous else "catalog_metadata",
        plan=decision,
        catalog_sources=links,
        catalog_record_id=record.dataset_id,
    )


async def link_resources(settings, request, search, target, state):
    if not isinstance(request, TurnRequest) or not search.cards:
        return search
    if target is None and state.formats:
        requested = stated_formats(request.query) & set(state.formats.include)
        if len(requested) == 1:
            target = ResourceTarget(format=next(iter(requested)))
    if target is None:
        return search
    try:
        matches = await asyncio.to_thread(
            catalog_answers.resource_links,
            settings,
            search.cards,
            target,
            request.query,
        )
    except (BundleError, EligibilityError, OSError):
        return search
    if matches:
        search.cards = [
            type(card).model_validate(
                {
                    **card.model_dump(),
                    "matched_resources": matches[card.dataset_id],
                }
            )
            if card.dataset_id in matches
            else card
            for card in search.cards
        ]
    return search

"""Answer a question about one of the displayed datasets."""

import asyncio

from depositarai.catalog.errors import BundleError
from depositarai.conditions.clock import normalize_context
from depositarai.eligibility import EligibilityError

from .. import catalog_answers, cues
from ..context import TurnContext
from ..translation import needs_translation
from ..wire.planner_models import CatalogTurnPlan
from ..wire.public_replies import MESSAGES
from ..wire.turn_replies import TurnResponse
from ..wire.types import ShownRecord, TurnRequest
from . import periods

ANSWER_TIMEOUT_S = 60


async def answer_record_question(
    turn: TurnContext,
    request: TurnRequest,
    records: list[ShownRecord],
    rank: int | None,
) -> TurnResponse:
    """Answer from the catalog, or ask which dataset the user means."""
    record = _meant_record(request, records, rank)
    turn.plan = CatalogTurnPlan(
        action="ask_about_identified_record",
        record_rank=record and record.rank,
        continue_record_question=request.record_question is not None,
    )
    if record is None:
        # The files of every dataset are out of reach, so do not ask which.
        rows = cues.requests_file_rows(request.query)
        if rows or cues.asks_file_contents(request.query):
            return _unreadable_files(turn)
        return _ask_which(turn)
    question = request.query
    if request.record_question:
        question = f"{request.record_question}\n{question}"
    try:
        evidence = await asyncio.to_thread(
            catalog_answers.evidence,
            turn.settings,
            record.dataset_id,
            question,
        )
        if evidence is None:
            return _ask_which(turn)
        answered = await _adjacent_answer(
            turn, request, record, evidence, question
        )
    except (BundleError, EligibilityError, OSError):
        return _ask_which(turn)
    if answered is None:
        answered = await _model_answer(turn, evidence, question)
    if not catalog_answers.still_eligible(turn.settings, record.dataset_id):
        return _ask_which(turn)
    status, text, links = answered
    if status == "needs_file_contents":
        return _unreadable_files(turn)
    unclear = status == "ambiguous_file"
    if unclear and len(records) > 1 and not request.focused_dataset_id:
        return _ask_which(turn)
    return turn.response(
        "clarification_required" if unclear else "ok",
        text,
        reason="catalog_reference" if unclear else "catalog_metadata",
        catalog_sources=links,
        catalog_record_id=record.dataset_id,
    )


def _meant_record(request, records, rank):
    """Take the record in focus when the message names none."""
    for row in records:
        if row.rank == rank:
            return row
    if rank is not None:
        # The dataset was withdrawn after it was shown.
        return None
    if len(records) == 1 == len(request.previous_dataset_ids):
        return records[0]
    focus = request.focused_dataset_id
    return next((row for row in records if row.dataset_id == focus), None)


def _unreadable_files(turn):
    return turn.response(
        "rejected",
        MESSAGES["file_contents_unavailable"],
        reason="file_contents_unavailable",
        catalog_sources=[],
    )


def _ask_which(turn):
    return turn.response(
        "clarification_required",
        "Which displayed dataset do you mean? Please give its number or name."
        if needs_translation(turn.request.query)
        else "你指的是哪一筆已顯示的資料集？請提供卡片序號或名稱。",
        reason="catalog_reference",
        catalog_sources=[],
    )


async def _adjacent_answer(turn, request, record, evidence, question):
    """Cite the files of 上一期 or the next year, when the dataset has them."""
    adjacent = periods.adjacent_request(question)
    if not adjacent or cues.requests_file_rows(question):
        return None
    shown = await catalog_answers.condition_metadata(
        turn.settings, request.previous_dataset_ids
    )
    if record.dataset_id not in shown:
        return None
    resources = evidence[-1]
    matching = periods.adjacent_resources(
        question,
        resources,
        shown[record.dataset_id],
        shown.values(),
        *adjacent,
    )
    if not matching:
        return None
    text, links = catalog_answers.render_period_answer(
        evidence, matching, needs_translation(question)
    )
    return "answer", text, links


async def _model_answer(turn, evidence, question):
    _, _, offered, resources = evidence
    clock = normalize_context(turn.clock)
    output = {}
    if offered:
        output = await turn.call(
            "conversation_catalog_answer",
            catalog_answers.answer_payload(
                question,
                offered,
                len(resources),
                clock["reference_date"] if clock else None,
            ),
            ANSWER_TIMEOUT_S,
        )
    return catalog_answers.render_answer(
        output, evidence, question, needs_translation(turn.request.query)
    )

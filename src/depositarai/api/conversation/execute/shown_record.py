"""Answer a question about one of the displayed datasets."""

import asyncio
import re
from collections.abc import Mapping
from typing import Any

from depositarai.api.conversation import (
    catalog_answers,
    catalog_records,
    cues,
    file_quotes,
)
from depositarai.api.conversation.catalog_answers import CatalogAnswer
from depositarai.api.conversation.catalog_records import Evidence
from depositarai.api.conversation.context import TurnContext
from depositarai.api.conversation.notices import area_label
from depositarai.api.conversation.translation import needs_translation
from depositarai.api.conversation.turn.mention_parts import Mention
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.wire.public_replies import MESSAGES
from depositarai.api.conversation.wire.turn_plan import CatalogTurnPlan
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.conversation.wire.types import ShownRecord, TurnRequest
from depositarai.api.retrieval.results import coverage_counties, place_relation
from depositarai.api.shared.admission import Busy
from depositarai.api.shared.backend_contract import BackendFailure
from depositarai.api.shared.catalog import readable
from depositarai.catalog.search_terms import literal_text
from depositarai.conditions.clock import normalize_context
from depositarai.site import BUILT_IN, SITE

from . import periods

ANSWER_TIMEOUT_S = 60
# A file may answer the question, or say more than the catalog does.
OPEN_STATUSES = {"described", "insufficient", "partial", "needs_file_contents"}
NOTHING_IN_FILES = (
    "檔案中已讀取的部分也沒有答案。",
    "The parts of its files that this site has read don’t have the answer "
    "either.",
)


def earlier_search_notice(
    turn: TurnContext, request: TurnRequest, number: int
) -> TurnResponse:
    """Stop before a rank or the focus can select a card from this list."""
    turn.plan = CatalogTurnPlan(
        action="ask_about_earlier_search",
        earlier_search=number,
        record_rank=None,
    )
    topic = request.earlier_topics[number - 1]
    text = (
        f"This seems to be about your earlier search for “{topic}”. To ask "
        "about its datasets, go back to that search first, then ask again. "
        "If you mean the current list, add “on this page” to your question."
        if needs_translation(request.query)
        else f"這個問題看起來是指先前的搜尋「{topic}」。請先回到那次搜尋，再問"
        "一次。如果你指的是目前的清單，請在問題中加上「這一頁的」。"
    )
    return turn.response("ok", text, reason="earlier_search")


def _only_picks(message: str, record: ShownRecord | None):
    """Whether a message has only the number or the title of a card."""
    name = re.sub(r"^\W+|\W+$", "", literal_text(message))
    return cues.is_rank(message) or bool(
        record and name in literal_text(record.title)
    )


async def answer_record_question(
    turn: TurnContext[TurnRequest],
    request: TurnRequest,
    records: list[ShownRecord],
    rank: int | None,
) -> TurnResponse:
    """Answer from the catalog or a file, or ask which dataset is meant."""
    record = _meant_record(request, records, rank)
    asked, question = request.record_question, request.query
    # With one dataset in focus, the site has asked for the file instead.
    for_card = _meant_record(request, records, None) is None
    picked = for_card and _only_picks(question, record)
    # A new question takes the place of the open one.
    replaces = for_card and not picked and re.search(r"[?？]\s*$", question)
    turn.plan = CatalogTurnPlan(
        action="ask_about_identified_record",
        record_rank=record and record.rank,
        continue_record_question=asked is not None and not replaces,
    )
    if asked and picked:
        # 第一筆 after "How many files does it have?" asks nothing itself.
        # The open question says what to answer, and in which language.
        question = asked
        focus = record and record.dataset_id
        request = request.model_copy(
            update={"query": asked, "focused_dataset_id": focus}
        )
        turn.use_message(request)
    elif asked:
        question = f"{asked}\n{question}"
    if record is None:
        return await _answer_from_any(turn, records, rank, question)
    if answer := await _place_answer(turn, record, question):
        return answer
    with readable():
        evidence = await asyncio.to_thread(
            catalog_records.evidence,
            turn.settings,
            record.dataset_id,
            question,
            request.state.time,
        )
    if evidence is None:
        return _ask_another(turn)
    answered = await _adjacent_answer(
        turn, request, record, evidence, question
    )
    quoted = None
    if answered is None:
        answered, quoted = await _catalog_and_files(
            turn, record, evidence, question
        )
    if not catalog_records.still_eligible(turn.settings, record.dataset_id):
        return _ask_another(turn)
    return quoted or _record_reply(turn, request, records, record, answered)


def _record_reply(
    turn: TurnContext,
    request: TurnRequest,
    records: list[ShownRecord],
    record: ShownRecord,
    answered: CatalogAnswer,
):
    status, text, links, entries, known = answered
    if status == "needs_file_contents" and not known:
        return _unreadable_files(turn, text, record.dataset_id)
    unclear = status == "ambiguous_file"
    one = entries or request.focused_dataset_id or len(records) == 1
    if unclear and not one:
        return _ask_which(turn)
    return turn.response(
        "clarification_required" if unclear else "ok",
        text,
        reason="catalog_reference" if unclear else "catalog_metadata",
        catalog_sources=links,
        catalog_record_id=record.dataset_id,
    )


# A place can also qualify a file, a licence or a publisher. Match the
# question around the place, including a reference to the displayed card.
_COVERAGE = re.compile(
    r"(?:(?:[這这那]筆|[這这那]份)?(?:資料集?)?\s*"
    r"(?:有|是否)?\s*(?:涵[蓋盖]|覆[蓋盖])"
    r"|(?:does\s+)?(?:it|(?:the|this|that)\s+"
    rf"(?:{cues._RESULT}|one\b))\s+covers?)\s*$",
    re.I,
)


def _asks_coverage(question: str, place: Mention):
    start, end = place.span
    before = cues._RESULT_RANK.sub(
        lambda match: "" if match["han"] else "record", question[:start]
    )
    return bool(
        _COVERAGE.fullmatch(before.strip())
        and re.fullmatch(r"\s*[嗎吗]?\s*[?？]?", question[end:])
    )


async def _place_answer(turn: TurnContext, record: ShownRecord, question: str):
    """Use the catalog for a place question about the selected record."""
    if SITE.address != BUILT_IN.address or cues.asks_file_contents(question):
        return None
    mentions = read_mentions(question)
    if len(mentions) != 1 or mentions[0].field != "place":
        return None
    mention = mentions[0]
    if len(mention.values) != 1 or mention.cue not in {"", "only"}:
        return None
    english = needs_translation(question)
    if not _asks_coverage(question, mention):
        return None
    place = mention.values[0]
    if not place.startswith("county:"):
        return None
    key = record.dataset_id
    rows = await catalog_records.condition_metadata(turn.settings, [key])
    if key not in rows:
        return _ask_another(turn)
    text = _area_text(rows[key], place, int(english))
    if not catalog_records.still_eligible(turn.settings, key):
        return _ask_another(turn)
    return turn.response(
        "ok",
        f"《{record.title}》\n{text}",
        reason="catalog_metadata",
        catalog_sources=[],
        catalog_record_id=key,
    )


def _area_text(metadata: Mapping[str, Any], place: str, lang: int):
    code = place.partition(":")[2]
    name = area_label(place, english=bool(lang))
    relation = place_relation(metadata, place)
    counties = coverage_counties(metadata)
    if relation == "county_only":
        key = f"county:{metadata['inferred_county']}"
        county = area_label(key, english=bool(lang))
        return (
            f"目錄只記載{county}，無法確認是否涵蓋{name}。",
            f"The catalog only says {county}. "
            f"We can’t tell whether that includes {name}.",
        )[lang]
    if relation == "unknown" or counties is None:
        return (
            f"目錄沒有說明是否涵蓋{name}。",
            f"The catalog doesn’t say whether it covers {name}.",
        )[lang]
    if relation == "town" or relation is None and code in counties:
        return (
            f"依目錄的記載，它至少涵蓋一部分的{name}。",
            f"According to the catalog, it covers at least part of {name}.",
        )[lang]
    return (
        f"依目錄的記載，它不涵蓋{name}。",
        f"According to the catalog, it doesn’t cover {name}.",
    )[lang]


def _meant_record(
    request: TurnRequest, records: list[ShownRecord], rank: int | None
):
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


async def _answer_from_any(
    turn: TurnContext,
    records: list[ShownRecord],
    rank: int | None,
    question: str,
):
    """Look into the files of all datasets when the message names none."""
    if rank is not None:
        # The dataset with this number is gone, or there never was one.
        shown = rank <= len(turn.request.previous_dataset_ids)
        return _ask_another(turn) if shown else _ask_which(turn)
    count = cues.file_count_format(question)
    if count is not None or catalog_records.asks_licence(question):
        # The catalog has it for each dataset, so no file answers instead.
        return _ask_which(turn)
    message = turn.request.query
    about_files = cues.requests_file_rows(message) or cues.asks_file_contents(
        message
    )
    quoted = await file_quotes.answer(
        turn, records, question, about_files=about_files
    )
    if quoted:
        return quoted
    return _unreadable_files(turn) if about_files else _ask_which(turn)


def _unreadable_files(
    turn: TurnContext, text: str = "", dataset_id: str | None = None
):
    # The text has the title of the dataset. The website has to know which one,
    # to check it before it shows a saved copy.
    return turn.response(
        "rejected",
        text or MESSAGES["file_contents_unavailable"],
        reason="file_contents_unavailable",
        catalog_sources=[],
        catalog_record_id=dataset_id if text else None,
    )


def _ask_which(turn: TurnContext):
    return _ask(
        turn,
        "你指的是哪一筆資料集？請輸入編號或名稱。",
        "Which dataset do you mean? Please give its number or name.",
    )


def _ask_another(turn: TurnContext):
    """The dataset is known, but was withdrawn after it was shown."""
    return _ask(
        turn,
        "目前無法查詢這筆資料集，它可能已經撤下。請改問其他筆，或重新搜尋。",
        "This dataset can’t be checked now. It may have been withdrawn. "
        "Please ask about another one, or search again.",
    )


def _ask(turn: TurnContext, chinese: str, english: str):
    return turn.response(
        "clarification_required",
        english if needs_translation(turn.request.query) else chinese,
        reason="catalog_reference",
        catalog_sources=[],
    )


async def _adjacent_answer(
    turn: TurnContext,
    request: TurnRequest,
    record: ShownRecord,
    evidence: Evidence,
    question: str,
):
    """Cite the files of 上一期 or the next year, when the dataset has them."""
    adjacent = periods.adjacent_request(question)
    if not adjacent or cues.requests_file_rows(question):
        return None
    shown = await catalog_records.condition_metadata(
        turn.settings, request.previous_dataset_ids
    )
    if record.dataset_id not in shown:
        return None
    resources = evidence.resources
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
    return CatalogAnswer("answer", text, links)


async def _catalog_and_files(
    turn: TurnContext,
    record: ShownRecord,
    evidence: Evidence,
    question: str,
):
    """Answer from the catalog, and quote the files if they may say more."""
    fmt = cues.file_count_format(question)
    if fmt is not None and record.file_count is not None:
        text = catalog_records.file_count_answer(
            turn.settings,
            record,
            fmt.upper(),
            needs_translation(turn.request.query),
        )
        text = f"《{record.title}》\n{text}"
        return CatalogAnswer("answer", text, []), None
    answered = catalog_answers.render_answer(
        await _choice(turn, evidence, question),
        evidence,
        question,
        needs_translation(turn.request.query),
    )
    status, text, links, entries, known = answered
    if status not in OPEN_STATUSES:
        return answered, None
    described = status == "described"
    nothing = (
        NOTHING_IN_FILES[needs_translation(turn.request.query)]
        if status in {"insufficient", "partial"}
        else None
    )
    above = text if described else entries
    quoted = await file_quotes.answer(
        turn,
        [record],
        question,
        about_files=not described,
        nothing=nothing,
        titled=bool(above),
    )
    if nothing and quoted and not quoted.quotes:
        return answered._replace(text=f"{text}\n{quoted.message}"), None
    if quoted and above:
        update: dict[str, Any] = {"message": f"{above}\n{quoted.message}"}
        if known:
            # Then a file without an answer is no refusal.
            update |= {"status": "ok", "reason": "catalog_metadata"}
        if described:
            update["catalog_sources"] = links
        quoted = quoted.model_copy(update=update)
    return answered, quoted


async def _choice(turn: TurnContext, evidence: Evidence, question: str):
    clock = normalize_context(turn.clock)
    try:
        return await turn.call(
            "conversation_catalog_answer",
            catalog_answers.answer_payload(
                question,
                evidence,
                clock["reference_date"] if clock else None,
            ),
            ANSWER_TIMEOUT_S,
        )
    except (BackendFailure, Busy) as error:
        if evidence.offered:
            raise
        # The program can still say that the dataset has no files.
        turn.log_failure(
            "conversation_catalog_answer_failed",
            stage=turn.stage,
            kind=type(error).__name__,
        )
        return {}

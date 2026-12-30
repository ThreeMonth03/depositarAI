"""Search the catalog."""

import asyncio
import logging
import time
from collections.abc import Sequence
from dataclasses import replace
from typing import Any, ClassVar

from depositarai.api.conversation import (
    cues,
    references,
)
from depositarai.api.conversation import notices as condition_notices
from depositarai.api.conversation.agents.catalog_search import SEARCH_MODELS
from depositarai.api.conversation.commit import (
    PlannedSearch,
    pack_notices,
)
from depositarai.api.conversation.context import TurnContext
from depositarai.api.conversation.flow import MessagePiece
from depositarai.api.conversation.translation import (
    TranslationReplyError,
    call_adapter,
    checked_forms,
    needs_translation,
)
from depositarai.api.conversation.turn.subjects import without_area
from depositarai.api.conversation.turn.topic_text import without_place_name
from depositarai.api.conversation.wire.condition_edits import (
    ChoosePlace,
    ConditionEditRequest,
    RepeatCondition,
    RestoreCondition,
    SetCondition,
)
from depositarai.api.conversation.wire.public_replies import (
    MESSAGES,
    UNAVAILABLE,
)
from depositarai.api.conversation.wire.turn_replies import (
    SearchWords,
    TurnResponse,
)
from depositarai.api.conversation.wire.types import (
    CountSelection,
    SearchState,
    TurnRequest,
    translation_note,
)
from depositarai.api.retrieval.candidates import SearchHints
from depositarai.api.retrieval.conditions import (
    executable_conditions,
    public_conditions,
)
from depositarai.api.retrieval.schemas import (
    SHORT_LIST,
    Conditions,
    RemovalCounts,
    RetrievalRequest,
    RetrievalResponse,
    RetrievalText,
)
from depositarai.api.retrieval.search_run import RetrievalFailure
from depositarai.api.shared.backend import RETRIEVAL_TIMEOUT_S, BackendFailure
from depositarai.api.shared.backend_contract import before_deadline
from depositarai.api.shared.catalog import sealed_bundle, withdrawals
from depositarai.api.shared.session_cache import has_time_left
from depositarai.conditions.clock import normalize_context
from depositarai.eligibility import EligibilityError
from depositarai.http_server.request_audit import log_diagnostic

from .browse import CountTopic, browse_count, browse_search
from .ranking_text import (
    MAX_RANKED_CHARS,
    message_words,
    missing_phrases,
    search_words,
    subject_text,
    with_message_words,
    with_preferred_area,
)
from .resources import link_resources

LOGGER = logging.getLogger(__name__)
TRANSLATION_DEADLINE_S = 15


class Search(MessagePiece[PlannedSearch]):
    """Find the datasets, sort them and remember this search."""

    Input = PlannedSearch
    Output: ClassVar[dict[str, type]] = {"reply": TurnResponse}
    possible_models = ("answer", *SEARCH_MODELS)

    async def run(self, turn: TurnContext, value: PlannedSearch):
        if (
            not value.count_selection
            and turn.request.state.place != value.state.place
            and value.state.has_map_area
            and not turn.retrieval.facets.supports_place
        ):
            return "reply", _refusal(turn, RetrievalFailure.CONDITIONS)
        turn.plan = value.plan
        turn.latest_first = value.latest_first
        turn.stage = "retrieval_pipeline"
        reply = await self._search(turn, value)
        if reply.status == "ok" and reply.search is not None:
            omitted = value.omitted
            if "condition_filter_unavailable" in reply.search.warnings:
                omitted = [*omitted, "place"]
            turn.pending_commit = value.plan.action, omitted
        elif value.count_answer and reply.status != "ok":
            return "reply", turn.count_fallback or value.count_answer
        return "reply", reply

    async def _search(self, turn: TurnContext, planned: PlannedSearch):
        if planned.state.browse or planned.count_selection:
            return await _browse(turn, planned)
        if turn.settings.literal_search or planned.reference:
            text = RetrievalText(query=planned.state.topic)
            return await _rank(turn, planned, text, None)
        text, failed = await _subject_text(turn, planned.state)
        return await _rank(
            turn,
            planned,
            text,
            turn.request.message,
            translation_failed=failed,
        )


class LiteralSearch(Search):
    """Search without a language model.

    Use words and meaning, with filters from the visitor.
    """

    possible_models = ("embedding",)


async def _look_up_topic(turn: TurnContext, count: CountSelection):
    ids = ()
    if count.reference:
        ids = await references.reference(turn.settings, count.scope.topic)
        if not ids:
            return turn.response(
                "clarification_required",
                (
                    "目錄裡已經沒有這個資料集或檔案，請再問一次數量。",
                    "This dataset or file is no longer in the catalog. "
                    "Ask for the number again.",
                )[count.lang],
            )
    return CountTopic(count.forms, ids, count.quoted)


async def _browse(turn: TurnContext, planned: PlannedSearch):
    count = planned.count_selection
    context = normalize_context(turn.clock)
    if not count:
        search = await asyncio.to_thread(
            browse_search,
            turn.settings,
            turn.request,
            planned.state,
            turn.request_id,
            context,
        )
        if search is None:
            return _refusal(turn, "browse_unavailable")
        return await _found(turn, planned, search)
    topic = await _look_up_topic(turn, count)
    if isinstance(topic, TurnResponse):
        return topic
    result = await asyncio.to_thread(
        browse_count,
        turn.settings,
        turn.request,
        count,
        turn.request_id,
        context,
        topic,
        planned.count_scan,
    )
    if result is None:
        return _refusal(turn, "browse_unavailable")
    search, answer = result
    notice = answer + translation_note(count.translation_failed, count.lang)
    if planned.count_answer:
        turn.count_fallback = planned.count_answer.model_copy(
            update={
                "message": notice,
                "count_selection": count if search.cards else None,
            }
        )
        if not search.cards:
            return turn.count_fallback
    return await _found(
        turn, planned, search, _count_text(count), followup_notice=notice
    )


def _count_text(count: CountSelection):
    if not count.scope.topic or not count.forms:
        return None
    primary, *alternates = count.forms
    return _translated_text(count.scope, primary, alternates)


def _translated_text(state: SearchState, topic: str, forms: Sequence[str]):
    """Keep one Chinese form of a topic, or all English forms."""
    if needs_translation(topic):
        return subject_text(state, next(iter(forms), None), [])
    return subject_text(state, None, forms)


def retrieval_request(text: RetrievalText, state: SearchState, top_k: int):
    """Send the same public filters for ranked and plain recall."""
    return RetrievalRequest(
        **text.model_dump(),
        top_k=top_k,
        conditions=Conditions.model_validate(
            public_conditions(state.model_dump())
        ),
    )


def retrieval_reply(turn: TurnContext, result: dict[str, Any]):
    """Check the result of a search, and add its times to the turn's."""
    result["context_used"] = normalize_context(turn.clock)
    search = RetrievalResponse.model_validate(result)
    turn.timing |= {"search_" + k: v for k, v in search.timing_ms.items()}
    return search


async def _rank(
    turn: TurnContext,
    planned: PlannedSearch,
    text: RetrievalText,
    message: str | None,
    *,
    translation_failed: bool = False,
):
    request, state = turn.request, planned.state
    if planned.added_words:
        text = RetrievalText.model_validate(
            {**text.model_dump(), "search_words": planned.added_words}
        )
    expanded = text.expanded()
    prefixes: dict[str, str] = {}
    ranked = with_preferred_area(expanded, state.place, prefixes=prefixes)
    if len(f"{ranked.query} {planned.message_words}") > MAX_RANKED_CHARS:
        # A story around the question finds other datasets than its topic.
        planned = replace(planned, message_words="")
    result = await turn.retrieval.search(
        retrieval_request(ranked, state, request.top_k),
        turn.request_id,
        turn.session,
        capture_replay=turn.capture_replay,
        request_deadline=turn.deadline,
        hints=SearchHints(
            facet_topic=text.model_copy(update={"query": state.topic})
            if not planned.reference and state.topic
            else None,
            literal_query=message or request.query,
            column_subject=text.model_copy(update={"query": state.topic})
            if message and state.topic == planned.previous.topic
            else None,
            exact_ids=planned.exact_ids,
            exclude_version=cues.version_exclusion(message)
            if message
            else None,
            message_words=planned.message_words,
        ),
    )
    replay = result.pop("rerank_replay", None)
    pinned = result.pop("_pinned_first", None)
    search = retrieval_reply(turn, result)
    search._rerank_replay = replay
    search._pinned_first = pinned
    if search.status != "ok":
        return retrieval_failure(turn, search)
    words = search_words(
        text,
        ranked,
        prefixes,
        translation_failed=translation_failed,
        missing=await missing_phrases(
            turn.settings, message or state.topic, text.query
        ),
    )
    return await _found(turn, planned, search, text, ranked.query, words)


def retrieval_failure(turn: TurnContext, search: RetrievalResponse):
    """Log one fixed cause, never the warning text or a recovered error."""
    stage = next(
        (cause for cause in RetrievalFailure if cause in search.warnings),
        RetrievalFailure.RETRIEVAL,
    )
    return _refusal(turn, stage)


def _refusal(turn: TurnContext, stage: str):
    turn.log_failure("conversation_failed", stage=stage)
    return turn.response("unavailable", UNAVAILABLE)


def withdrawn_page(turn: TurnContext, search: RetrievalResponse):
    """Refuse a page with a withdrawn dataset, or without a readable list."""
    try:
        withdrawn = withdrawals(turn.settings).ids
    except EligibilityError:
        return _refusal(turn, RetrievalFailure.ELIGIBILITY)
    if withdrawn.isdisjoint(card.dataset_id for card in search.cards):
        return None
    return _refusal(turn, RetrievalFailure.ELIGIBILITY)


async def _found(
    turn: TurnContext,
    planned: PlannedSearch,
    search: RetrievalResponse,
    text: RetrievalText | None = None,
    ranking_query: str | None = None,
    words: SearchWords | None = None,
    *,
    followup_notice: str | None = None,
):
    search = await link_resources(turn.settings, turn.request, search, planned)
    if (
        text is not None
        and not planned.exact_ids
        and not planned.count_selection
    ):
        await _suggest_removals(turn, search, planned.state.topic, text)
    if ranking_query == planned.state.topic:
        ranking_query = None
    if refusal := withdrawn_page(turn, search):
        return refusal
    notices = _true_notices(turn.request, planned)
    if "condition_filter_unavailable" in search.warnings:
        notices.insert(0, condition_notices.unchecked_area(search))
    return turn.response(
        "ok",
        f"找到 {len(search.cards)} 筆資料集。",
        state=planned.state,
        search=search,
        notices=pack_notices(notices),
        reason="catalog_count" if planned.count_answer else "none",
        count_selection=planned.count_selection,
        followup_notice=followup_notice,
        retrieval_text=text
        and with_message_words(text, planned.message_words),
        search_words=words,
        ranking_query=ranking_query,
    )


def _true_notices(
    request: TurnRequest | ConditionEditRequest, planned: PlannedSearch
):
    """Leave out that nothing changed if only the words beside the topic did.

    They are final after the check of their length.
    """
    notices = list(planned.notices)
    if isinstance(request, TurnRequest):
        words = message_words(planned.previous, request.previous_search)
        unchanged = MESSAGES["search_unchanged"]
        if unchanged in notices and words != planned.message_words:
            notices.remove(unchanged)
    return notices


async def _suggest_removals(
    turn: TurnContext,
    search: RetrievalResponse,
    topic: str,
    text: RetrievalText,
):
    if (
        len(search.cards) > SHORT_LIST
        or search.applied_conditions is None
        or "filter_suggestions" not in getattr(turn.backend, "operations", ())
    ):
        return
    end = turn.deadline - 1
    if end <= time.monotonic():
        return
    conditions = executable_conditions(search.applied_conditions.model_dump())
    if not conditions or not topic:
        return
    try:
        withdrawn = frozenset(withdrawals(turn.settings).ids)
        excluded = []
        if excludes := cues.version_exclusion(turn.request.message or ""):
            # A search without the filter leaves this version out, too.
            rows = sealed_bundle(turn.settings).by_id
            excluded = [key for key in rows if excludes(rows[key]["title"])]
        with before_deadline(end):
            result = await turn.call(
                "filter_suggestions",
                {
                    "topic": topic,
                    "translation": text.query_zh
                    or next(iter(text.query_en), None),
                    "shown": [card.dataset_id for card in search.cards],
                    "conditions": conditions,
                    "withdrawn": sorted(withdrawn),
                    "excluded": excluded,
                },
                0.5,
            )
        if result["manifest_sha256"] != search.catalog_manifest_sha256:
            return
        if withdrawn == withdrawals(turn.settings).ids:
            search.filter_suggestions = RemovalCounts.model_validate(
                result
            ).suggestions
    except (RuntimeError, ValueError, TypeError, KeyError, OSError):
        return


def _edited_text(
    request: ConditionEditRequest, state: SearchState, saved: RetrievalText
):
    if isinstance(request.edit, RestoreCondition):
        # These forms already belong to the restored area and lunar date.
        return saved
    forms = [saved.query_zh or "", *saved.query_en]
    if isinstance(request.edit, SetCondition) and isinstance(
        request.edit.value, ChoosePlace
    ):
        forms = [
            without_place_name(form, request.edit.value.name) for form in forms
        ]
    elif (area := request.state.place) != state.place:
        forms = [without_area(form, area) for form in forms]
    chinese, *english = forms
    text = subject_text(state, chinese or None, list(filter(None, english)))
    if saved.search_words and state.topic == request.state.topic:
        return text.model_copy(update={"search_words": saved.search_words})
    return text


async def _subject_text(
    turn: TurnContext, state: SearchState
) -> tuple[RetrievalText, bool]:
    """Keep failure distinct from a successful answer with no other form."""
    request = turn.request
    if isinstance(request, ConditionEditRequest):
        saved = request.retrieval_text or RetrievalText(query=state.topic)
        # The words of the message come from EditConditions.
        subject = subject_text(state, None, []).query
        saved = saved.model_copy(update={"query": subject})
        # Retry an empty page without changing the words of a list
        # that the visitor is expanding.
        if (
            isinstance(request.edit, RepeatCondition)
            and not request.previous_dataset_ids
            and not (saved.query_zh or saved.query_en)
        ):
            forms = await topic_forms(turn, state.topic)
            update = (
                {"query_zh": next(iter(forms or ()), None)}
                if needs_translation(state.topic)
                else {"query_en": list(forms or ())}
            )
            return saved.model_copy(update=update), forms is None
        return _edited_text(request, state, saved), False
    forms = await topic_forms(turn, state.topic)
    text = _translated_text(state, state.topic, forms or ())
    return text, forms is None


async def topic_forms(
    turn: TurnContext, topic: str, timeout: float = TRANSLATION_DEADLINE_S
):
    """Return checked forms, reusing only this session's translations.

    A failed or late call leaves this turn to search with the original
    topic. Return None on failure, distinct from a model that supplied
    no translation. Later turns can try again.
    """
    if forms := kept_forms(turn, topic):
        return forms
    # Translation can fail and still leave a full recall attempt.
    end = turn.deadline - RETRIEVAL_TIMEOUT_S
    try:
        with before_deadline(end):
            output = await call_adapter(turn.call, {"topic": topic}, timeout)
        value = checked_forms(topic, output)
    except (BackendFailure, TimeoutError, TranslationReplyError) as error:
        log_diagnostic(
            LOGGER,
            "conversation_translation_failed",
            turn.request_id,
            kind=type(error).__name__,
        )
        return None
    if value:
        turn.retrieval.session_cache.put(
            "translation", turn.session, {_forms_key(turn, topic): value}
        )
    return value


def kept_forms(turn: TurnContext, topic: str):
    """Return the translation that this session already has, if any."""
    if not has_time_left(turn.session):
        return None
    return turn.retrieval.session_cache.get(
        "translation", _forms_key(turn, topic)
    )


def _forms_key(turn: TurnContext, topic: str):
    session = turn.session
    # Case can change the direction, e.g. GIS圖 and gis圖.
    direction = "zh" if needs_translation(topic) else "en"
    return session.key if session else None, f"{direction}:{topic.casefold()}"

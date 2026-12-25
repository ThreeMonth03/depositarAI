"""Order cards for display within the limits of their retrieval scores."""

import re
from collections.abc import Awaitable, Callable, Container, Iterable, Sequence
from itertools import groupby

from depositarai.api.conversation.catalog_answers import _HAN, search_terms
from depositarai.api.conversation.wire.public_replies import MESSAGES
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.retrieval.ranking import score_bands
from depositarai.api.retrieval.schemas import (
    Card,
    Conditions,
    RetrievalResponse,
    RetrievalText,
)
from depositarai.conditions.predicates import date_bounds

# Words that any catalog card may hold. They are no subject evidence.
_GENERIC_TERMS = re.compile(
    r"[資资]料集?|[數数][據据]|清[單单]|名[單单]|[統统][計计]|[紀記记][錄录]|"
    r"[的之和與与及]|\b(?:a|an|and|or|the|of|for|in|on|to|by|with|from|"
    r"data(?:sets?)?|lists?|records?|statistics|information|files?)\b",
    re.I,
)


def _date_rank(card: Card):
    coverage = card.temporal_coverage
    updated = card.metadata_modified[:10]
    for text in (coverage.end, coverage.start, updated):
        if text:
            try:
                return date_bounds(text)[1]
            except ValueError:
                continue
    return 0


def order_by_recency(search: RetrievalResponse):
    """Keep the relevance prefix and sort both bands stably by date."""
    count = search.relevant_count
    split = len(search.cards) if count is None else count
    first = range(split)
    rest = range(split, len(search.cards))

    def date_rank(index: int):
        card = search.cards[index]
        return (
            card.dataset_id == search._pinned_first,
            card.condition_parts.get("place") != "unknown",
            _date_rank(card),
        )

    order = sorted(first, key=date_rank, reverse=True) + sorted(
        rest, key=date_rank, reverse=True
    )
    return search.reordered(order)


def order_as_shown(search: RetrievalResponse, shown: Sequence[str]):
    """Put the cards of the page first, in their order.

    Relevant cards still come before weaker ones, and a pinned one leads.
    """
    if not shown:
        return search
    count = search.relevant_count or 0
    places = {key: place for place, key in enumerate(shown)}

    def place(index: int):
        key = search.cards[index].dataset_id
        return (
            key != search._pinned_first,
            index >= count,
            places.get(key, len(places)),
        )

    return search.reordered(sorted(range(len(search.cards)), key=place))


def order_by_area(search: RetrievalResponse, matched: Container[str]):
    if not matched or search.rerank_scores is None:
        return search
    bands = score_bands(dict(enumerate(search.rerank_scores)))
    count = search.relevant_count or 0

    def band(index: int):
        return (
            search.cards[index].dataset_id == search._pinned_first,
            index < count,
            bands[index],
        )

    def in_area(index: int):
        return search.cards[index].dataset_id in matched

    # Recency can interleave score bands. Promote only in contiguous runs
    # so this preference cannot move a card across a different score band.
    order = [
        index
        for _, group in groupby(range(len(search.cards)), key=band)
        for index in sorted(group, key=in_area, reverse=True)
    ]
    return search.reordered(order)


async def apply_area_preference(
    search: RetrievalResponse,
    result: TurnResponse,
    preferred_area_matches: Callable[
        [str, Iterable[str]], Awaitable[set[str] | None]
    ],
):
    place = result.state.place
    matched = (
        await preferred_area_matches(
            place, (card.dataset_id for card in search.cards)
        )
        if place and search.cards
        else set()
    )
    # A missing catalog cannot establish coverage for the returned cards.
    notices = (
        [MESSAGES["no_preferred_area_match"]]
        if matched is not None and not matched
        else []
    )
    search = order_by_area(
        search,
        _with_subject(search.cards, matched or (), result.retrieval_text),
    )
    applied = search.applied_conditions or Conditions()
    return search.model_copy(
        update={
            "applied_conditions": applied.model_copy(update={"place": place})
        }
    ), notices


def _with_subject(
    cards: Sequence[Card], matched: Container[str], text: RetrievalText | None
):
    """Return the covered cards whose text shares the subject.

    The ranked text also names the preferred area, so a card that only names
    the area can score near the subject matches. A covered card moves within
    its band only when at least half of the subject terms of one language,
    without generic words, appear in its title or snippet.
    """
    forms = (text.query, text.query_zh or "", *text.query_en) if text else ()
    subjects = [terms for form in forms if (terms := _subject_terms(form))]
    return {
        card.dataset_id
        for card in cards
        if card.dataset_id in matched
        and (found := search_terms(f"{card.title} {card.snippet}"))
        and any(2 * len(terms & found) >= len(terms) for terms in subjects)
    }


def _subject_terms(text: str):
    return {
        term
        for term in search_terms(_GENERIC_TERMS.sub(" ", text))
        if not _HAN.fullmatch(term) or len(term) == 2
    }

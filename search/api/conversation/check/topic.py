"""Read the literal subject of a new search request."""

import re

from .. import cues, extract, places
from ..planner_models import TurnPlan
from ..time import resolve_relative
from ..turn_replies import TurnResponse

_REQUEST_FILLER = re.compile(
    r"^(?:(?:the|these|those|same|all)\b\s*|(?:這些|那些|相同的|同樣的)\s*|的\s*)+"
    r"|(?:(?:\b(?:data(?:sets?)?|records?|ones?|instead|please|in|near|within"
    r"|from|across|of|for)\b|[資资]料(?:集)?|[紀记記][錄录]|這些|那些|的)"
    r"[\s,.]*)+$",
    re.I,
)


_DATE_CONNECTOR = re.compile(r"(?<!\S)(?:起|止|至|到|開始|為止)(?!\S)")
_SHOWN_ORDINAL = re.compile(rf"^第\s*{cues.NUMBER_WORD}\s*[個个筆笔份項项]")


def refers_to_result(subject, request):
    return bool(request.previous_dataset_ids and _SHOWN_ORDINAL.match(subject))


def strip_stated_places(
    text, *, covers=None, include_unresolved=False, titles=(), keep=None
):
    """Remove only positive place mentions outside quoted titles.

    :param keep: whether the name at a ``(start, end)`` span of a text
        begins a longer name, such as a river's, and stays.
    """
    named = places.stated_places(text)
    eligible = (
        name
        for name, keys in named.items()
        if (keys or include_unresolved) and (covers is None or covers(keys))
    )
    for name in sorted(eligible, key=len, reverse=True):
        text = _remove_place_span(text, name, titles, keep)
    return text


def comparison_subject(text):
    """Ignore geographic and filter words when comparing research topics."""
    text = strip_stated_places(text, include_unresolved=True)
    return extract.coverage_subject(cues._FOREIGN_QUALIFIER.sub(" ", text))


def _remove_place_span(text, name, titles, keep=None):
    spelling = rf"(?P<name>{re.escape(name)})"
    if name.isascii():
        preposition = r"(?:(?:in|within|near|around|across|from)\s+)?"
        spelling = rf"(?<![\w-]){preposition}{spelling}(?![\w-])"
    else:
        spelling += r"(?:\s*的)?"
    protected = (cues._TITLE_OR_QUOTE.pattern, *map(re.escape, titles))
    pattern = re.compile(
        "|".join((*protected, rf"(?P<place>{spelling})")), re.I
    )

    def removed(match):
        if match["place"] and not (keep and keep(text, match.span("name"))):
            return " "
        return match[0]

    return pattern.sub(removed, text)


def quoted_titles(query):
    return tuple(
        title
        for match in cues._TITLE_OR_QUOTE.finditer(query)
        if (title := match[0][1:-1].strip())
    )


def clean_subject(text):
    cleaned = " ".join(text.split()).strip(" ,，。.!?、")
    return _REQUEST_FILLER.sub("", cleaned).strip(" ,，。.!?、")


def stated_search_subjects(query):
    for clause in extract.query_clauses(query):
        if text := cues.search_request_object(clause):
            subject = _search_subject(clause, text)
            if subject:
                yield subject


def _search_subject(clause, text):
    if cues._TITLE_OR_QUOTE.search(clause):
        return ""
    unquoted = cues._without_quoted_text(text).strip()
    if unquoted in {"", "書名", "书名", "書目", "书目"}:
        return ""
    residual = extract.coverage_subject(text)
    return clean_subject(
        strip_stated_places(_DATE_CONNECTOR.sub(" ", residual))
    )


def has_resolved_scope(plan, request, text):
    """Leave existing title and unresolved time handling in charge."""
    calendar = extract.read_planning_value(text.calendar)
    if calendar.reason:
        return False
    if plan.relative_time is None:
        return True
    try:
        resolve_relative(
            plan.relative_time,
            request.context.model_dump() if request.context else None,
            text.temporal_query,
        )
    except (ValueError, OverflowError):
        return False
    return True


_INDEPENDENT_SEARCH = re.compile(
    r"^(?:unrelated(?: question| search)?|(?:a )?separate search|"
    r"(?:on )?a different topic|另一[個个][主題题]+|"
    r"另(?:外|行)?查|[換换]成搜[尋寻])"
    r"\s*(?:[:：,，]\s*|(?<=[查尋寻])\s*|\s+)(?P<topic>.+)",
    re.I,
)


def independent_search(query):
    """Read the subject of an explicitly independent search."""
    match = _INDEPENDENT_SEARCH.fullmatch(query)
    return match["topic"] if match else None


def independent_subject(query, clauses):
    """Read a new subject from an explicit independent search."""
    if subject := independent_search(query):
        return subject
    return clauses.topic_switch or clauses.retained_switch


def switch_fallback(reply, request, scope_search, clauses):
    # A rejection stands; only an unanswered clarification is recovered.
    if (
        scope_search
        and request.state.has_search
        and isinstance(reply, TurnResponse)
        and isinstance(reply.plan, TurnPlan)
        and reply.plan.action == "clarify"
        and reply.plan.reason not in {"unsafe", "none"}
    ):
        subject = independent_subject(request.query, clauses)
        if subject and cues.searchable_clue(subject):
            return subject
    return None

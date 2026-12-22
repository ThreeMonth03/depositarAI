"""Read the literal subject of a new search request."""

import re

from .. import cues, extract, place_names, places
from ..choice_grounding import (
    NUMBER_WORD,
    is_result_reference,
    qualifier_edit,
    question_switch_operand,
    unresolved_reference,
)
from ..file_grounding import carries_formats, carries_time, clears_files
from ..time import relative_literals, resolve_relative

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
    return extract.coverage_subject(place_names.without_foreign_places(text))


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


_RESULT_QUESTION = re.compile(
    r"^(?:這|这|那)(?:個|个|些|筆|笔)|^(?:它|前者|後者|后者)$"
    r"|\b(?:it|them|those|these|results?|how many|how much|which|who)\b"
    r"|多少|幾筆|几笔|哪[個个筆笔]|[結结]果",
    re.I,
)


_RESULT_ATTRIBUTE = re.compile(
    r"(?:(?:the|its|their)\s+)?(?:earlier|later|newer|older|other|more|less|"
    r"licen[cs]es?|publishers?|formats?|first|second|third|fourth|fifth|"
    r"[0-9]+(?:st|nd|rd|th))"
    rf"|(?:更早|較早|较早|更晚|較晚|较晚|更[新舊旧]|其他|其它|更多|"
    rf"授[權权]|[許许]可(?:[證证])?|[發发][布佈][者方]|出版[商者]|格式|"
    rf"第\s*{NUMBER_WORD}(?:[個个筆笔份項项])?)的?",
    re.I,
)


def question_switch_target(request):
    """Require a new searchable subject in an anchored follow-up question."""
    target = question_switch_operand(request.query)
    if not request.state.has_search or not target:
        return None
    target = cues._normalized(target)
    for phrase in relative_literals(target):
        target = target.replace(phrase, " ")
    clauses = extract.query_clauses(target)
    residual = comparison_subject(
        " ".join(
            clause
            for clause in clauses
            if not (
                carries_time(clause)
                or carries_formats(clause)
                or clears_files(clause)
            )
        )
    )
    if (
        unresolved_reference(residual)
        or _RESULT_ATTRIBUTE.fullmatch(residual)
        or is_result_reference(residual)
        or qualifier_edit("改為" + residual, None)
        or _RESULT_QUESTION.search(residual)
        or places.filter_operand(target)
        or places.ambiguous_area_operand(target)
    ):
        return None
    subject = clean_subject(residual)
    if subject.casefold() != request.state.topic.casefold() and (
        cues.searchable_clue(subject)
    ):
        return subject
    return None


def clarified_switch(reply, request, calendar, clauses, literal_plan):
    subject = clauses.topic_switch or clauses.retained_switch
    if (
        subject
        and request.state.has_search
        and reply.plan.clarification is None
    ):
        plan = literal_plan(request, calendar, subject)
        return plan.model_copy(update={"action": "new_search"})
    return None

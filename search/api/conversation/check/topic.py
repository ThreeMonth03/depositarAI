"""Read the literal subject of a new search request."""

import re

from pydantic import ValidationError

from .. import cues, extract, place_names, places
from ..file_edits import FormatConflict, apply_format_edit
from ..file_grounding import _FORMAT_WORD, _split_clauses, literal_format_patch
from ..time import resolve_relative
from ..wire_types import SearchState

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


_FILE_SUBJECT = re.compile(
    r"\s*(?:(?:tools?|tooling|librar(?:y|ies)|pars(?:ers?|ing)|readers?|"
    r"writers?|convert(?:ers?|ing)|conversion|validation|specifications?|"
    r"schemas?|standards?|errors?|bugs?|software|plugins?|packages?|"
    r"compatibility|tutorials?|notebooks?)\b|工具|[解剖]析|[轉转]換|規格|"
    r"[標标]準|[錯错][誤误]|函式庫|套件|程式|[軟软][體件]|教[學学程])",
    re.I,
)
_FILE_WRAPPER = re.compile(
    r"\b(?:only|files?|formats?|downloads?)\b|格式|副[檔档]名", re.I
)


def without_format_subjects(query):
    """Mask format words that modify a subject noun in file evidence."""
    parts = list(_split_clauses(query))
    for index in range(0, len(parts), 2):
        part = parts[index]
        for match in reversed(list(_FORMAT_WORD.finditer(part))):
            if _FILE_SUBJECT.match(part, match.end()) and not (
                _FILE_WRAPPER.search(part, 0, match.start())
            ):
                start, end = match.span()
                part = part[:start] + " " * (end - start) + part[end:]
        parts[index] = part
    return "".join(parts)


def applied_format_clause(clause, plan):
    if plan is None or plan.formats == "keep":
        return False
    try:
        edit = literal_format_patch(clause, SearchState())
        return bool(
            edit
            and apply_format_edit(None, edit)
            == apply_format_edit(None, plan.formats)
        )
    except (FormatConflict, ValidationError):
        return False


def format_topic(request, plan, fallback):
    if without_format_subjects(request.query) == request.query:
        return fallback(request, plan)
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

"""Build the text that ranks a planned search.

A filtered area is checked for every candidate, so its name stays out of the
text. A preferred area only orders the results, and its name in the metadata
is the only evidence for a dataset without structured coverage.
"""

import asyncio
import unicodedata
from collections.abc import Sequence

from depositarai.api.conversation.dates.calendar_masking import QUOTED_TITLE
from depositarai.api.conversation.translation import needs_translation
from depositarai.api.conversation.wire.turn_replies import SearchWords
from depositarai.api.conversation.wire.types import SearchState
from depositarai.api.retrieval.languages import (
    alternate_queries,
    translated_forms,
)
from depositarai.api.retrieval.schemas import RetrievalText
from depositarai.api.shared import catalog
from depositarai.api.shared.config import Settings
from depositarai.catalog import spatial
from depositarai.catalog.errors import BundleError
from depositarai.catalog.query import (
    MAX_QUERY_CHARS,
    normalize_query,
)
from depositarai.catalog.regions import ENGLISH_COUNTY_NAMES
from depositarai.catalog.search_terms import literal_text, phrase_pattern
from depositarai.conditions.query import is_area_preference
from depositarai.eligibility import EligibilityError

# The reranker reads 512 tokens, and the text of the dataset comes last.
MAX_RANKED_CHARS = MAX_QUERY_CHARS // 2


def subject_text(
    state: SearchState, chinese: str | None, english: Sequence[str]
) -> RetrievalText:
    """Write the subject with its translations and without the area."""
    query = state.topic
    if state.unapplied_time:
        # Text search still finds a lunar date that no filter can hold.
        date = state.unapplied_time.text
        if not query or _has_room(query, date):
            query = f"{query} {date}".lstrip()
    return RetrievalText(query=query, query_zh=chinese, query_en=list(english))


def message_words(state: SearchState, saved: RetrievalText | None):
    """Return what stands after the subject in the text of a search."""
    if not saved or not state.topic:
        return ""
    subject = subject_text(state, None, []).query + " "
    if not saved.query.startswith(subject):
        return ""
    return saved.query.removeprefix(subject)


def with_message_words(text: RetrievalText, words: str):
    """Keep the words after the subject, for an edit of this search."""
    query = f"{text.query} {words}".strip()
    return text.model_copy(update={"query": query})


def with_preferred_area(
    text: RetrievalText,
    place: str | None,
    *,
    prefixes: dict[str, str] | None = None,
) -> RetrievalText:
    """Put the name of a preferred area before each form of the subject.

    A subject so long that the name would push out its end stays alone. The
    area still orders the results by their coverage.
    """
    if place is None or not is_area_preference(place):
        return text
    chinese, english = area_names(place.partition(":")[2])

    def named(form: str):
        name = english if needs_translation(form) else chinese
        if not name or literal_text(name) in literal_text(form):
            return form
        if not _has_room(name, form):
            return form
        ranked = f"{name} {form}"
        if prefixes is not None:
            prefixes[normalize_query(ranked)] = normalize_query(name)
        return ranked

    return RetrievalText(
        query=named(text.query),
        query_zh=text.query_zh and named(text.query_zh),
        query_en=[named(form) for form in text.query_en],
    )


def _has_room(first: str, second: str):
    """Return False if a search would no longer read the whole subject."""
    text = f"{first} {second}"
    longest = max(len(text), len(unicodedata.normalize("NFKC", text)))
    return longest <= MAX_QUERY_CHARS


def search_words(
    text: RetrievalText,
    ranked: RetrievalText,
    prefixes: dict[str, str],
    *,
    translation_failed: bool,
    missing: list[str],
):
    """Show only the distinct forms that actually reach both index branches.

    The words of the message aren't named, because the visitor wrote them.
    """
    places: dict[str, None] = {}

    def subject(form: str):
        if name := prefixes.get(form):
            places[name] = None
            return form.removeprefix(name + " ")
        return form

    primary = subject(normalize_query(ranked.query))
    original = normalize_query(text.query)
    extra = primary.removeprefix(original + " ")
    others = []
    if extra != primary:
        primary = original
        others.append(extra)
    forms = translated_forms(ranked)
    first = normalize_query(forms[0]) if forms else None
    translation = None
    for form in alternate_queries(ranked):
        if form == first:
            translation = subject(form)
        else:
            others.append(subject(form))
    return SearchWords(
        your_words=primary,
        translation=translation,
        also_looked_for=others,
        preferred_place=list(places),
        translation_unavailable=translation_failed,
        missing_phrases=missing,
    )


def _missing(settings: Settings, phrases: list[str]):
    bundle = catalog.sealed_bundle(settings)
    excluded = catalog.withdrawals(settings).ids
    patterns = {phrase: phrase_pattern(phrase) for phrase in phrases}
    for doc in bundle.documents:
        if doc["dataset_id"] in excluded:
            continue
        for field in ("title", "notes"):
            text = literal_text(doc[field])
            for phrase, pattern in tuple(patterns.items()):
                if pattern.search(text):
                    del patterns[phrase]
        if not patterns:
            return []
    if excluded != catalog.withdrawals(settings).ids:
        return []
    return list(patterns)


def quoted_phrases(message: str, subject: str):
    """Keep only quotations that belong to the subject."""
    # A quoted format or publisher may have become a filter.
    topic = literal_text(subject)
    phrases = []
    for match in QUOTED_TITLE.finditer(message):
        phrase = match[0][1:-1].strip()
        if phrase and phrase_pattern(phrase).search(topic):
            phrases.append(phrase)
    return phrases


async def missing_phrases(settings: Settings, message: str, subject: str):
    """Only report absence when the whole catalog could be checked."""
    phrases = quoted_phrases(message, subject)
    if not phrases:
        return []
    try:
        return await asyncio.to_thread(_missing, settings, phrases)
    except (BundleError, OSError, EligibilityError):
        return []


def area_names(code: str):
    name = spatial.areas()[code][0]
    if len(name) == 2:
        # Several cities have a 東區, so the city stays with the name.
        return spatial.area_name(code), None
    # 宜蘭 is also in the titles that say 宜蘭縣.
    return name[:-1], ENGLISH_COUNTY_NAMES.get(code)

"""Build the text that ranks a planned search.

A filtered area is checked for every candidate, so its name stays out of the
text. A preferred area only orders the results, and its name in the metadata
is the only evidence for a dataset without structured coverage.
"""

import asyncio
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
from depositarai.catalog.query import MAX_QUERY_CHARS, normalize_query
from depositarai.catalog.search_terms import literal_text, phrase_pattern
from depositarai.conditions.query import is_area_preference
from depositarai.eligibility import EligibilityError

# English metadata names counties; a town has no settled English name.
_ENGLISH_NAMES = {
    "09007": "Matsu",
    "09020": "Kinmen",
    "10002": "Yilan",
    "10004": "Hsinchu County",
    "10005": "Miaoli",
    "10007": "Changhua",
    "10008": "Nantou",
    "10009": "Yunlin",
    "10010": "Chiayi County",
    "10013": "Pingtung",
    "10014": "Taitung",
    "10015": "Hualien",
    "10016": "Penghu",
    "10017": "Keelung",
    "10018": "Hsinchu City",
    "10020": "Chiayi City",
    "63000": "Taipei",
    "64000": "Kaohsiung",
    "65000": "New Taipei",
    "66000": "Taichung",
    "67000": "Tainan",
    "68000": "Taoyuan",
}


def subject_text(
    state: SearchState, chinese: str | None, english: Sequence[str]
) -> RetrievalText:
    """Write the subject with its translations and without the area."""
    query = state.topic
    if state.unapplied_time:
        # Text search still finds a lunar date that no filter can hold.
        suffix = " " + state.unapplied_time.text
        query = query[: MAX_QUERY_CHARS - len(suffix)].rstrip() + suffix
    return RetrievalText(query=query, query_zh=chinese, query_en=list(english))


def with_preferred_area(
    text: RetrievalText,
    place: str | None,
    *,
    prefixes: dict[str, str] | None = None,
) -> RetrievalText:
    """Put the name of a preferred area before each form of the subject."""
    if place is None or not is_area_preference(place):
        return text
    chinese, english = area_names(place.partition(":")[2])

    def named(form: str):
        name = english if needs_translation(form) else chinese
        if not name or literal_text(name) in literal_text(form):
            return form
        ranked = f"{name} {form}"[:MAX_QUERY_CHARS]
        if prefixes is not None:
            prefixes[normalize_query(ranked)] = normalize_query(name)
        return ranked

    return RetrievalText(
        query=named(text.query),
        query_zh=text.query_zh and named(text.query_zh),
        query_en=[named(form) for form in text.query_en],
    )


def search_words(
    text: RetrievalText,
    ranked: RetrievalText,
    prefixes: dict[str, str],
    *,
    translation_failed: bool,
    missing: list[str],
):
    """Show only the distinct forms that actually reach both index branches."""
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
    return name[:-1], _ENGLISH_NAMES.get(code)

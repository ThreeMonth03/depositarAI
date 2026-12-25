"""Build the text that ranks a committed search.

A filtered area is checked for every candidate, so its name stays out of the
text. A preferred area only orders the results, and its name in the metadata
is the only evidence for a dataset without structured coverage.
"""

from collections.abc import Sequence

from depositarai.api.conversation.translation import needs_translation
from depositarai.api.conversation.wire.types import SearchState
from depositarai.api.retrieval.schemas import RetrievalText
from depositarai.catalog import spatial
from depositarai.catalog.query import MAX_QUERY_CHARS
from depositarai.conditions.query import is_area_preference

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
    text: RetrievalText, place: str | None
) -> RetrievalText:
    """Put the name of a preferred area before each form of the subject."""
    if place is None or not is_area_preference(place):
        return text
    chinese, english = _area_names(place.partition(":")[2])

    def named(form: str):
        name = english if needs_translation(form) else chinese
        if not name or name.casefold() in form.casefold():
            return form
        return f"{name} {form}"[:MAX_QUERY_CHARS]

    return RetrievalText(
        query=named(text.query),
        query_zh=text.query_zh and named(text.query_zh),
        query_en=[named(form) for form in text.query_en],
    )


def _area_names(code: str):
    name = spatial.areas()[code][0]
    if len(name) == 2:
        # Several cities have a 東區, so the city stays with the name.
        return spatial.area_name(code), None
    # 宜蘭 is also in the titles that say 宜蘭縣.
    return name[:-1], _ENGLISH_NAMES.get(code)

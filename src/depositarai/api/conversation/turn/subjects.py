"""Build the subject of the next search, including names of places."""

from collections.abc import Collection, Iterable, Mapping, Sequence

from depositarai.api.conversation.places.matching import Anchor
from depositarai.api.conversation.wire.types import SearchState
from depositarai.catalog.query import MAX_QUERY_CHARS

from .mention_parts import Mention
from .mentions import read_mentions
from .place_mentions import names_place
from .topic_text import (
    NAMED_ROLES,
    named_in,
    trimmed,
    without_conditions,
    without_name,
    without_nearby,
    without_place_name,
)


def _without_waivers(
    topic: str,
    slots: Mapping[str, Mention],
    roles: Mapping[str, str],
    subject: str,
):
    """Drop 不限時間 first: PDF 不限時間 is no longer name than PDF."""
    waived = [
        mention
        for key, mention in slots.items()
        if mention.cue in {"any", "keep"} and roles.get(key) != "topic"
    ]
    return without_conditions(topic, waived, (), subject)


def _loose_places(
    slots: Mapping[str, Mention],
    usable_roles: Mapping[str, str],
    edited: Collection[str],
):
    """Find the wanted places that no filter can hold, such as 日本."""
    places = {
        key: item for key, item in slots.items() if item.field == "place"
    }
    if {usable_roles.get(key) for key in places} & {"remove", "keep"}:
        return {}
    return {
        key: mention.text
        for key, mention in places.items()
        if key in usable_roles and key not in edited and names_place(mention)
    }


def _subject(
    topic: str,
    slots: Mapping[str, Mention],
    usable_roles: Mapping[str, str],
    loose: Mapping[str, str],
    current: str,
    anchors: Sequence[Anchor],
):
    """Leave the conditions out of the topic, apart from the named ones."""
    named = [key for key, role in usable_roles.items() if role in NAMED_ROLES]
    named += loose
    kept = [slots[key].text for key in named]
    kept.extend(item.feature for item in anchors)
    dropped = [mention for key, mention in slots.items() if key not in named]
    subject = without_conditions(topic, dropped, kept, current)
    for mention in dropped:
        if mention.anchor and mention.anchor.parent:
            subject = without_name(subject, mention.anchor.parent)
    return without_nearby(subject, anchors) if anchors else subject


def without_area(
    topic: str, area: str | None, given: Collection[str] = ()
) -> str:
    """Drop the names of the area that ends, apart from the given ones.

    A search without an area can have a place that no filter holds in its
    topic. 台中公廁 becomes 公廁, but 台北港 stays, because 港 is no subject.
    """
    for mention in read_mentions(topic) if topic else ():
        if mention.text not in given and _ends_with(mention, area):
            topic = without_name(topic, mention.text)
    return trimmed(topic)


def _with_new_place(
    draft: SearchState,
    subject: str,
    area: str | None,
    loose: Mapping[str, str],
):
    """Drop the area that ends from the topic and add the loose places."""
    draft = draft.updated({"topic": without_area(draft.topic, area)})
    if not loose:
        return draft, subject
    subject = _with_place_names(subject or draft.topic, loose.values())
    subject = subject[:MAX_QUERY_CHARS]
    return draft, subject


def _with_subject(draft: SearchState, subject: str):
    """Search for the subject, or browse by the conditions alone."""
    if subject:
        return draft.updated({"topic": subject, "browse": False})
    if draft.topic:
        return draft
    if draft == SearchState():
        return None
    return as_browse(draft)


def as_browse(draft: SearchState):
    """Use the conditions alone, without ranking by a preferred place."""
    draft = draft.updated({"browse": True, "topic": ""})
    kind, _, code = (draft.place or "").partition(":")
    # A list without a subject has no order of relevance to prefer a place.
    return draft.with_place(f"county:{code}") if kind == "prefer" else draft


def without_open_names(state: SearchState):
    """Remove from each open choice of a place its own name.

    The first choice kept the subject with all names. The next one starts
    from what is left of it.
    """
    return state.updated(
        {
            "place_choices": {
                name: choice.model_copy(
                    update={"topic": without_place_name(choice.topic, name)}
                )
                for name, choice in state.place_choices.items()
            }
        }
    )


def _ends_with(mention: Mention, area: str | None):
    codes = {value.partition(":")[2] for value in mention.values}
    ends = codes == {area.partition(":")[2]} if area else len(codes) != 1
    return ends and names_place(mention)


def topic_anchors(mentions: Iterable[Mention]):
    return [
        item.anchor
        for item in mentions
        if item.anchor and item.cue not in {"exclude", "remove"}
    ]


def with_anchor_names(subject: str, anchors: Sequence[Anchor]):
    """Keep the feature itself, apart from the area that locates it."""
    return _with_place_names(subject, (item.feature for item in anchors))


def _with_place_names(subject: str, names: Iterable[str]):
    missing = [name for name in names if not named_in(name, subject)]
    return " ".join([*missing, subject]).strip()

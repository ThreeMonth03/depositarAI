"""Apply the planner's roles to the committed search."""

import unicodedata
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Literal

from depositarai.api.conversation.notices import (
    ambiguous_place_notice,
    excluded_places_notice,
    omitted_notice,
    place_notices,
    searched_as_text_notice,
    unset_choice_notice,
)
from depositarai.api.conversation.places.matching import (
    resolve_area,
)
from depositarai.api.conversation.wire.types import (
    PLACE_FIELDS,
    PlaceOptions,
    SearchState,
)
from depositarai.catalog.choices import CHOICES_BY_NAME
from depositarai.catalog.query import MAX_QUERY_CHARS
from depositarai.conditions.query import is_area_preference

from .edits import _NOT_EXCLUDED, _area_key, _with_conditions
from .file_polarity import may_refuse
from .mention_parts import Mention, numbered
from .period_mentions import YEARLESS, names_year
from .place_mentions import names_place
from .roles import (
    SEARCH_KINDS,
    UNREAD_CUES,
    allowed_roles,
    has_condition,
    says_to_keep,
)
from .subjects import (
    _loose_places,
    _subject,
    _with_new_place,
    _with_subject,
    _without_waivers,
    topic_anchors,
    with_anchor_names,
    without_area,
)
from .topic_text import (
    NAMED_ROLES,
    copied_in,
    copy_key,
    named_in,
    without_place_name,
    without_signed_lists,
)

# "order" sorts the results without limiting them. A notice names the rest:
# "topic" and "text" only look for the phrase, "text" because no filter can
# hold the place, and "ended" ends a limit that the search cannot exclude.
Placement = Literal["state", "topic", "text", "ended", "order", "notice"]
# The other conditions are one field each.
_KEPT_NAMES = {"time": ("time", "unapplied_time"), "place": PLACE_FIELDS}
_NO_LIMITS: Mapping[str, str] = {}


@dataclass(frozen=True)
class Applied:
    """Account for each mention in the resulting search and its notices.

    If the search is limited to Yilan, "exclude Yilan" lifts that limit.
    The mention is placed as "ended" and named in a notice because the
    search cannot exclude the county.
    """

    state: SearchState
    notices: tuple[str, ...]
    # The one place that accounts for each numbered mention.
    placed: dict[str, Placement]
    # The mentions that a notice names.
    named: tuple[Mention, ...]
    # Without a subject or a condition, there is nothing to search for.
    needs_topic: bool = False
    # The message keeps a filter of the search before.
    keeps_filter: bool = False


def apply_roles(
    state: SearchState,
    mentions: tuple[Mention, ...],
    roles: dict[str, str],
    topic: str | None,
    kind: str,
    limits: Mapping[str, str] = _NO_LIMITS,
) -> Applied:
    """Commit the roles that the wording and the state can express.

    Every other mention is left out of the search and named in a notice.
    """
    requested_roles = _with_shared_roles(mentions, roles, state)
    slots = numbered([_located(item, state, kind) for item in mentions])
    if kind not in SEARCH_KINDS:
        return _applied(state, slots, requested_roles, {}, needs_topic=True)
    topic = unicodedata.normalize("NFKC", topic or "")
    topic = _without_waivers(topic, slots, requested_roles, state.topic)
    topic = without_signed_lists(topic, slots, requested_roles)
    usable_roles = _settled_roles(slots, requested_roles, state, topic)
    base, applied = _base(state, kind, slots, usable_roles, limits)
    draft, edited = _with_conditions(base, slots, usable_roles)
    loose = (
        {}
        if draft.has_map_area
        else _loose_places(slots, usable_roles, edited)
    )
    anchors = topic_anchors(slots.values())
    subject = _subject(topic, slots, usable_roles, loose, state.topic, anchors)
    has_new_area = any(slots[key].field == "place" for key in edited)
    leaves_area = limits.get("place") == "remove"
    if loose or has_new_area or leaves_area:
        given = [item.text for item in slots.values() if item.field == "place"]
        subject = without_area(subject, state.place, given)
        draft, subject = _with_new_place(draft, subject, state.place, loose)
        if loose and not has_new_area:
            draft = draft.with_place(None)
    if anchors:
        subject = with_anchor_names(subject or draft.topic, anchors)
        subject = subject[:MAX_QUERY_CHARS]
    draft = _with_subject(draft, subject)
    if draft is None:
        return _applied(state, slots, requested_roles, {}, needs_topic=True)
    if draft.place_choices and draft.topic != state.topic:
        draft = draft.updated({"place_choices": {}})
    # An exclusion can lift a limit and still need a notice.
    in_force = _edited_placements(
        draft, slots, applied + edited, requested_roles
    )
    kept = _placements(draft, slots, usable_roles, in_force, loose)
    result = _applied(draft, slots, requested_roles, kept)
    fields = _kept_fields(slots, usable_roles, limits)
    return replace(result, keeps_filter=_has_filter(state, fields))


def _with_shared_roles(
    mentions: Sequence[Mention], roles: dict[str, str], state: SearchState
):
    """Give the names of one area the same role, as in 只看宜蘭（Yilan）.

    The planner may mark only one of them. Its doubt still counts if the
    wording speaks against the role, as in 不是不要宜蘭，要 Yilan.
    """
    areas = {
        key: item
        for key, item in numbered(mentions).items()
        if item.field == "place" and len(item.values) == 1
    }
    given = defaultdict(set)
    for key, item in areas.items():
        given[item.values] |= {roles.get(key, "unsure")} - {"unsure"}
    return roles | {
        key: role
        for key, item in areas.items()
        if len(given[item.values]) == 1 and item.cue not in UNREAD_CUES
        for role in given[item.values]
        if role in allowed_roles(item, state)
    }


def _located(mention: Mention, state: SearchState, kind: str):
    """Give 那附近 the area in force; 3月 has no year in a new search."""
    if (
        kind == "new_search"
        and state.time
        and YEARLESS.match(mention.text)
        and not names_year(mention.text)
    ):
        return replace(mention, values=())
    if mention.cue == "nearby" and not mention.values:
        area = state.place or resolve_area(state.topic)[0] or ""
        kind, _, code = area.partition(":")
        if kind in {"county", "prefer", "near"}:
            return replace(mention, values=(f"county:{code}",))
    return mention


def _settled_roles(
    slots: Mapping[str, Mention],
    roles: Mapping[str, str],
    state: SearchState,
    topic: str,
):
    """Settle each role and keep a format in the topic when it is in a name.

    PDF readers are a subject. A role that also asks for PDF files then
    contradicts the topic, so it is not applied.
    """
    usable_roles, texts = {}, []
    for key, mention in slots.items():
        if role := _settled_role(mention, roles.get(key), state):
            usable_roles[key] = role
            if role in NAMED_ROLES:
                texts.append(mention.text)
    files = [
        (key, mention)
        for key, mention in slots.items()
        if mention.field in {"formats", "extensions"}
        and "topic" in allowed_roles(mention, state)
    ]
    # Every copy of a name counts for the first mention of it.
    first = {copy_key(mention): key for key, mention in reversed(files)}
    for key, mention in files:
        if first[copy_key(mention)] == key and any(
            copied_in(mention, topic, texts, state.topic, inside=True)
        ):
            agrees = usable_roles.get(key, "topic") == "topic"
            usable_roles[key] = "topic" if agrees else "unsure"
            texts.append(mention.text)
    return usable_roles


def _kept_fields(
    slots: Mapping[str, Mention],
    usable_roles: Mapping[str, str],
    limits: Mapping[str, str],
):
    """Name what the message keeps, by its wording or by the planner."""
    roles = [(slots[key].field, role) for key, role in usable_roles.items()]
    return [name for name, role in (*roles, *limits.items()) if role == "keep"]


def _has_filter(state: SearchState, fields: Collection[str]):
    """Whether the search has one of these filters. "all" means any."""
    names = {*_state_names(fields)}
    if "all" in fields:
        names = SearchState.model_fields.keys() - {"topic", "browse"}
    return any(getattr(state, name, None) for name in names)


def _base(
    state: SearchState,
    kind: str,
    slots: Mapping[str, Mention],
    usable_roles: Mapping[str, str],
    limits: Mapping[str, str],
):
    """End the conditions in force, apart from those that the user keeps."""
    keeps = [key for key, role in usable_roles.items() if role == "keep"]
    lifts = [
        key
        for key, role in usable_roles.items()
        if slots[key].field == "all" and role == "remove"
    ]
    fields = _kept_fields(slots, usable_roles, limits)
    if "all" in fields or kind == "refine" and not lifts:
        return _without_limits(state, limits), keeps
    names = _state_names(fields)
    if state.has_map_area and not lifts:
        # The user sees the drawn area on the map, also in a new search.
        names += PLACE_FIELDS
    topic = state.topic if kind == "refine" else ""
    kept = {name: getattr(state, name) for name in names}
    return SearchState(topic=topic).updated(kept), keeps + lifts


def _state_names(fields: Iterable[str]):
    return [
        name for field in fields for name in _KEPT_NAMES.get(field, (field,))
    ]


def _without_limits(state: SearchState, limits: Mapping[str, str]):
    """End the limits that the planner removes without a phrase for them."""
    ended = [field for field, role in limits.items() if role == "remove"]
    kept = state.model_dump(exclude={*_state_names(ended)})
    return SearchState.model_validate(kept)


def _edited_placements(
    draft: SearchState,
    slots: Mapping[str, Mention],
    edited: Collection[str],
    roles: Mapping[str, str],
) -> dict[str, Placement]:
    """Say whether an edit set its condition or only ended the limit to it.

    The search cannot exclude 宜蘭, so 不要宜蘭 only ends the limit.
    """
    return {
        key: "ended"
        if roles.get(key) == "exclude"
        and slots[key].field in _NOT_EXCLUDED
        and (
            not getattr(draft, slots[key].field)
            or slots[key].field == "place"
            and is_area_preference(draft.place)
        )
        else "state"
        for key in edited
    }


def _placements(
    draft: SearchState,
    slots: Mapping[str, Mention],
    usable_roles: Mapping[str, str],
    in_force: Mapping[str, Placement],
    loose: Mapping[str, str],
):
    """Say where the search holds each mention that it uses."""
    kept: dict[str, Placement] = {**in_force, **dict.fromkeys(loose, "text")}
    for key, role in usable_roles.items():
        if role == "topic" and named_in(slots[key].text, draft.topic):
            kept[key] = "topic"
    # A period answers how new the data must be, so it replaces the order.
    if not (draft.time or draft.unapplied_time):
        latest = (key for key, item in slots.items() if item.cue == "latest")
        kept = {**dict.fromkeys(latest, "order"), **kept}
    return kept


def _applied(
    state: SearchState,
    slots: Mapping[str, Mention],
    roles: Mapping[str, str],
    kept: Mapping[str, Placement],
    *,
    needs_topic: bool = False,
):
    """Name every mention that no condition or order holds."""
    placed: dict[str, Placement] = {
        key: kept.get(key)
        or ("state" if _is_held(state, item, roles.get(key)) else "notice")
        for key, item in slots.items()
    }
    left = {
        key: mention
        for key, mention in slots.items()
        if not _shown(state, mention, placed[key])
    }
    ambiguous = {
        key: item
        for key, item in left.items()
        if item.field == "place" and len(item.values) > 1
    }
    choices = {} if needs_topic else _place_options(state, ambiguous, roles)
    notices = tuple(
        ambiguous_place_notice(
            item.text,
            [value.partition(":")[2] for value in item.values],
            offered=item.text in choices,
        )
        for item in ambiguous.values()
    )
    remaining = {
        key: item for key, item in left.items() if key not in ambiguous
    }
    notices += _other_notices(remaining, roles, placed)
    if not needs_topic and not ambiguous and state.place_choices:
        choices = state.place_choices
        notices += tuple(place_notices(state))
    if not needs_topic and (choices or state.place_choices):
        state = state.updated({"place_choices": choices})
    return Applied(state, notices, placed, tuple(left.values()), needs_topic)


def _is_held(state: SearchState, mention: Mention, role: str | None):
    """Whether a name without a role is the filter already.

    "Back to tides, in English" can return to a search in English. A refused
    name is not the filter that lets it in.
    """
    group = getattr(state, mention.field, None)
    named = mention.bare and mention.values and role in {None, "unsure"}
    if not (named and group):
        return False
    if may_refuse(mention.source):
        refused = mention.cue == "undecided"
        return refused and {*mention.values} <= {*group.exclude}
    return {*mention.values} == {*group.include}


def _other_notices(
    left: Mapping[str, Mention],
    roles: Mapping[str, str],
    placed: Mapping[str, Placement],
):
    omitted, places, searched, ended = [], [], [], []
    unset = defaultdict(list)
    for key, mention in left.items():
        excluded = _is_exclusion(mention, roles.get(key))
        value = mention.text.removeprefix("-") if excluded else mention.text
        if placed[key] == "ended":
            ended.append(mention.text)
        elif placed[key] in {"text", "topic"}:
            searched.append(mention.text)
        elif not _can_set(mention, roles.get(key)):
            unset[mention.field].append(mention.text)
        elif mention.field == "place" and excluded:
            places.append(value)
        else:
            omitted.append(("排除 " if excluded else "") + value)
    others = (
        searched_as_text_notice(searched),
        omitted_notice(omitted),
        *(
            unset_choice_notice(CHOICES_BY_NAME[name], unset[name])
            for name in unset
        ),
        excluded_places_notice(places),
        omitted_notice(ended, "removed"),
    )
    return tuple(filter(None, others))


def _place_options(
    state: SearchState,
    ambiguous: Mapping[str, Mention],
    roles: Mapping[str, str],
):
    if state.place:
        return {}
    return {
        item.text: _options_for(state, item, role)
        for key, item in ambiguous.items()
        if (role := _settled_role(item, roles.get(key), state))
        in {"include", "near"}
    }


def _options_for(state: SearchState, mention: Mention, role: str):
    topic = state.topic
    if not mention.anchor:
        topic = without_place_name(topic, mention.text)
    areas = [
        _area_key(replace(mention, values=(value,)), role)
        for value in mention.values
    ]
    if not topic:
        areas = [area.replace("prefer:", "county:") for area in areas]
    return PlaceOptions(topic=topic, areas=areas)


def _is_exclusion(mention: Mention, role: str | None):
    return mention.cue != "refused_twice" and "exclude" in {mention.cue, role}


def _shown(state: SearchState, mention: Mention, place: Placement):
    """Whether a condition or the order of the results has the mention."""
    if mention.field == "other" and mention.anchor:
        # 學校附近 needs no notice, because the school is in the topic.
        return True
    if place in {"text", "topic"}:
        # In "PDF readers as PDF", the second PDF filters by the first too.
        return bool(mention.values) and has_condition(state, mention)
    return place in {"state", "order"}


# What the planner's "include" means beside such wording.
_WRITTEN_ROLES = {
    "nearby": "near",
    "from": "from",
    "start": "from",
    "until": "until",
    "end": "until",
}


def _accepted_role(mention: Mention, role: str | None, state: SearchState):
    """Return the role that the planner and the wording agree about."""
    accepted = {*allowed_roles(mention, state)} - {"unsure"}
    if mention.cue == "refused_twice":
        # Two refusals reject no value, but can lift an exclusion.
        condition = getattr(state, mention.field)
        excluded = {*getattr(condition, "exclude", ())}
        lifts = excluded.issuperset(mention.values)
        accepted -= {"exclude"} if lifts else {"exclude", "remove"}
    written = {"whole": "only", "added": "also"}.get(mention.cue)
    if role in {"also", "only"} and written in accepted:
        return written
    return role if role in accepted else None


def _settled_role(mention: Mention, role: str | None, state: SearchState):
    """Return a role that can be applied, completed by a written bound."""
    if says_to_keep(state, mention):
        return "keep"
    if mention.bare and role == "unsure" and mention.cue != "undecided":
        # In budgets of Moon Lab by Moon Lab, the topic keeps one of the two.
        return role
    role = _accepted_role(mention, role, state)
    if role in {None, "topic"} or mention.cue == "any":
        return role
    if role == "exclude" and mention.field in _NOT_EXCLUDED:
        return "remove" if has_condition(state, mention) else None
    if not (_can_set(mention, role) or _already_applied(mention, role, state)):
        return None
    if not (mention.values or mention.cue == "lunar" or names_place(mention)):
        return None
    return _WRITTEN_ROLES.get(mention.cue, role) if role == "include" else role


def _can_set(mention: Mention, role: str | None):
    """Whether the table lets a question include or exclude this value."""
    choice = CHOICES_BY_NAME.get(mention.field)
    side = "exclude" if role == "exclude" else "include"
    return choice is None or role == "remove" or side in choice.from_question


def _already_applied(mention: Mention, role: str | None, state: SearchState):
    side = "exclude" if role == "exclude" else "include"
    held = getattr(getattr(state, mention.field, None), side, ())
    return {*mention.values} <= {*held}

"""Apply the planner's roles to the committed search."""

import re
import unicodedata
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from functools import partial
from itertools import pairwise
from typing import Literal

from depositarai.api.conversation import cues
from depositarai.api.conversation.dates.calendar_masking import QUOTED_TITLE
from depositarai.api.conversation.dates.calendar_ranges import open_bound_parts
from depositarai.api.conversation.format_wording import (
    _FORMAT_DESCRIPTION,
    _FORMAT_SCOPE,
    _OR,
    FORMAT_LABEL,
)
from depositarai.api.conversation.notices import (
    ambiguous_place_notice,
    excluded_places_notice,
    omitted_notice,
    place_notices,
    searched_as_text_notice,
    unset_choice_notice,
)
from depositarai.api.conversation.places.matching import (
    _nearest_as_nearby,
    resolve_area,
    supported_anchor,
)
from depositarai.api.conversation.places.names import names_feature
from depositarai.api.conversation.wire.catalog_edits import Group
from depositarai.api.conversation.wire.types import (
    PLACE_FIELDS,
    LunarTime,
    PlaceOptions,
    SearchState,
)
from depositarai.api.retrieval.schemas import (
    CatalogCondition,
    ExtensionCondition,
    FormatCondition,
)
from depositarai.api.shared.dates import Interval
from depositarai.catalog.choices import CATALOG_FIELDS, CHOICES
from depositarai.catalog.query import MAX_QUERY_CHARS
from depositarai.conditions.predicates import date_bounds
from depositarai.conditions.query import is_area_preference

from .mentions import (
    Mention,
    numbered,
    read_mentions,
)
from .place_mentions import names_place
from .roles import (
    SEARCH_KINDS,
    UNREAD_CUES,
    allowed_roles,
    holds,
    keeps,
)
from .wording import YEARLESS

_PREPOSITION = re.compile(r"\b(?:around|as|at|for|from|in|of)\s+$", re.I)
# The words that exclude a place leave the topic with it.
_EXCEPT = re.compile(
    r"(?:除了|排除|不是|不要|不含|\b(?:except(?:\s+for)?|excluding|outside"
    r"(?:\s+of)?|other\s+than|not\s+in))\s*$",
    re.I,
)
_OUTSIDE = re.compile(r"^\s*[以之]外(?:的)?")
# "order" sorts the results without limiting them. A notice names the rest:
# "topic" and "text" only look for the phrase, "text" because no filter can
# hold the place, and "ended" ends a limit that the search cannot exclude.
Edit = tuple[Mention, str]
Placement = Literal["state", "topic", "text", "ended", "order", "notice"]
_NOT_EXCLUDED = {"time", "place"}
_CHOICES = {choice.name: choice for choice in CHOICES}
# The topic keeps the phrase, even when its role is not applied.
_NAMED_ROLES = {"topic", "unsure"}
# The other conditions are one field each.
_KEPT_NAMES = {"time": ("time", "unapplied_time"), "place": PLACE_FIELDS}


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


def apply_roles(
    state: SearchState,
    mentions: tuple[Mention, ...],
    roles: dict[str, str],
    topic: str | None,
    kind: str,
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
    topic = _without_signed_lists(topic, slots, requested_roles)
    usable_roles = _settled_roles(slots, requested_roles, state, topic)
    base, applied = _base(state, kind, slots, usable_roles)
    draft, edited = _with_conditions(base, slots, usable_roles)
    loose = (
        {}
        if draft.has_map_area
        else _loose_places(slots, usable_roles, edited)
    )
    subject = _subject(topic, slots, usable_roles, loose, state.topic)
    if loose or any(slots[key].field == "place" for key in edited):
        given = [item.text for item in slots.values() if item.field == "place"]
        subject = without_area(subject, state.place, given)
        draft, subject = _with_new_place(draft, subject, state.place, loose)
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
    return _applied(draft, slots, requested_roles, kept)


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
    if kind == "new_search" and state.time and YEARLESS.match(mention.text):
        return replace(mention, values=())
    if mention.cue == "nearby" and not mention.values:
        area = state.place or resolve_area(state.topic)[0] or ""
        kind, _, code = area.partition(":")
        if kind in {"county", "prefer", "near"}:
            return replace(mention, values=(f"county:{code}",))
    return mention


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
    return _without_conditions(topic, waived, (), subject)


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
            if role == "topic":
                texts.append(mention.text)
    for key, mention in slots.items():
        if mention.field in {"formats", "extensions"} and (
            "topic" in allowed_roles(mention, state)
            and any(_copied(mention, topic, texts, state.topic, inside=True))
        ):
            agrees = usable_roles.get(key, "topic") == "topic"
            usable_roles[key] = "topic" if agrees else "unsure"
            texts.append(mention.text)
    return usable_roles


def _base(
    state: SearchState,
    kind: str,
    slots: Mapping[str, Mention],
    usable_roles: Mapping[str, str],
):
    """End the conditions in force, apart from those that the user keeps."""
    keeps = [key for key, role in usable_roles.items() if role == "keep"]
    lifts = [
        key
        for key, role in usable_roles.items()
        if slots[key].field == "all" and role == "remove"
    ]
    fields = [slots[key].field for key in keeps]
    if "all" in fields or kind == "refine" and not lifts:
        return state, keeps
    names = [
        name for field in fields for name in _KEPT_NAMES.get(field, (field,))
    ]
    if state.has_map_area and not lifts:
        # The user sees the drawn area on the map, also in a new search.
        names += PLACE_FIELDS
    topic = state.topic if kind == "refine" else ""
    kept = {name: getattr(state, name) for name in names}
    return SearchState(topic=topic).updated(kept), keeps + lifts


def _with_conditions(
    state: SearchState,
    slots: Mapping[str, Mention],
    usable_roles: Mapping[str, str],
):
    """Edit each field at once, or leave it alone when its edits conflict."""
    applied = []
    for field, edit in _EDITS.items():
        chosen = {
            key: (slots[key], role)
            for key, role in usable_roles.items()
            if slots[key].field == field and role not in _NAMED_ROLES
        }
        chosen = _beside_kept(_without_superseded(chosen))
        edits = [edit for edit in chosen.values() if edit[1] != "keep"]
        if not edits:
            continue
        try:
            _check_limits(list(chosen.values()))
            edited = state.updated(edit(state, edits))
        except ValueError:
            continue
        if not any(_still_holds(edited, *item) for item in edits):
            state = edited
            applied.extend(chosen)
    return state, applied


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
):
    """Leave the conditions out of the topic, apart from the named ones."""
    named = [key for key, role in usable_roles.items() if role in _NAMED_ROLES]
    named += loose
    return _without_conditions(
        topic,
        [mention for key, mention in slots.items() if key not in named],
        [slots[key].text for key in named],
        current,
    )


def without_area(
    topic: str, area: str | None, given: Collection[str] = ()
) -> str:
    """Drop the names of the area that ends, apart from the given ones.

    A search without an area can have a place that no filter holds in its
    topic. 台中公廁 becomes 公廁, but 台北港 stays, because 港 is no subject.
    """
    for mention in read_mentions(topic) if topic else ():
        if mention.text not in given and _ends_with(mention, area):
            topic = _without_name(topic, mention.text)
    return cues._EDGE_FILLER.sub("", " ".join(topic.split()))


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
    return draft.with_place(None), subject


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
        if role == "topic" and _named_in(slots[key].text, draft.topic):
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
        key: kept.get(key, "notice") for key in slots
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
        *(unset_choice_notice(_CHOICES[name], unset[name]) for name in unset),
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
    topic = without_place_name(state.topic, mention.text)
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
    if place in {"text", "topic"}:
        # In "PDF readers as PDF", the second PDF filters by the first too.
        return bool(mention.values) and holds(state, mention)
    return place in {"state", "order"}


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


def without_place_name(topic: str, name: str):
    """Remove just the chosen phrase, leaving other names in the subject."""
    return cues._EDGE_FILLER.sub(
        "", " ".join(_without_name(topic, name).split())
    )


def _ends_with(mention: Mention, area: str | None):
    codes = {value.partition(":")[2] for value in mention.values}
    ends = codes == {area.partition(":")[2]} if area else len(codes) != 1
    return ends and names_place(mention)


def _without_name(topic: str, name: str):
    for match in reversed([*_occurrences(name, topic)]):
        before, after = _around(topic, match, "place")
        if not (
            names_feature(topic, match.span()) or re.match(r"\w(?!\w)", after)
        ):
            topic = f"{before} {after}"
    return topic


def _with_place_names(subject: str, names: Iterable[str]):
    missing = [name for name in names if not _named_in(name, subject)]
    return " ".join([*missing, subject]).strip()[:MAX_QUERY_CHARS]


def _without_superseded(chosen: Mapping[str, Edit]):
    """Leave out what a later "only" takes back: 也要 CSV，不，只要 XLSX.

    The roles in one list, as in 改成 CSV 和 XLSX, do not contradict.
    """
    current = {}
    for key, (mention, role) in chosen.items():
        if role == "only":
            current = {
                earlier: (other, given)
                for earlier, (other, given) in current.items()
                if given not in {"also", "include"} or other.run == mention.run
            }
        current[key] = mention, role
    return current


def _keeps_file(mention: Mention, role: str):
    """Whether one value of several stays, so the others can change."""
    one = not mention.values or mention.field in _NOT_EXCLUDED
    return role == "keep" and not one


def _beside_kept(chosen: Mapping[str, Edit]):
    """Add the new format when the message keeps another: 別刪 PDF，要 CSV."""
    kept = any(_keeps_file(*edit) for edit in chosen.values())
    return {
        key: (item, "also" if kept and role == "only" else role)
        for key, (item, role) in chosen.items()
    }


def _still_holds(state: SearchState, mention: Mention, role: str):
    return role == "remove" and mention.cue != "any" and holds(state, mention)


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
    if keeps(state, mention):
        return "keep"
    role = _accepted_role(mention, role, state)
    if role in {None, "topic"} or mention.cue == "any":
        return role
    if role == "exclude" and mention.field in _NOT_EXCLUDED:
        return "remove" if holds(state, mention) else None
    if not (_can_set(mention, role) or _in_force(mention, role, state)):
        return None
    if not (mention.values or mention.cue == "lunar" or names_place(mention)):
        return None
    return _WRITTEN_ROLES.get(mention.cue, role) if role == "include" else role


def _can_set(mention: Mention, role: str | None):
    """Whether the table lets a question include or exclude this value."""
    choice = _CHOICES.get(mention.field)
    side = "exclude" if role == "exclude" else "include"
    return choice is None or role == "remove" or side in choice.from_question


def _in_force(mention: Mention, role: str | None, state: SearchState):
    side = "exclude" if role == "exclude" else "include"
    held = getattr(getattr(state, mention.field, None), side, ())
    return {*mention.values} <= {*held}


def _edit_time(state: SearchState, edits: Sequence[Edit]):
    lifted = any(role == "remove" for _, role in edits)
    wanted = [edit for edit in edits if edit[1] != "remove"]
    lunar = [mention for mention, _ in wanted if mention.cue == "lunar"]
    if lunar:
        if len(wanted) > 1:
            raise ValueError("a lunar date cannot join a civil period")
        text = LunarTime(calendar="lunar", text=lunar[0].text)
        return {"time": None, "unapplied_time": text}
    interval = _with_ends(None if lifted else state.time, wanted)
    return {"time": interval, "unapplied_time": None}


# Such a date can stand beside another one, as in 2019 或 2020 年.
_BESIDE = {"added", "unclear_bound"}


def _with_ends(interval: Interval | None, edits: Sequence[Edit]):
    """Set the ends that the turn names and keep the other one."""
    if not edits:
        return interval
    for (first, left), (last, right) in pairwise(edits):
        if {left, right} == {"from", "until"} and _OR.search(
            first.source[first.span[1] : last.span[0]]
        ):
            raise ValueError("alternative bounds cannot form one period")
    starts: set[str | None] = {
        mention.values[0] for mention, role in edits if role == "from"
    }
    ends: set[str | None] = {
        mention.values[1] for mention, role in edits if role == "until"
    }
    if whole := _whole_periods(interval, edits):
        start, end = _joined_periods(whole)
        starts.add(start)
        ends.add(end)
    if len(starts) > 1 or len(ends) > 1:
        raise ValueError("one end of the period has two dates")
    start, end = next(iter(starts), None), next(iter(ends), None)
    return _with_dates(interval, start, end, edits)


def _whole_periods(interval: Interval | None, edits: Sequence[Edit]):
    """Collect the periods to join, with the one in force for 再加上 2016 年.

    :raises ValueError: when a period narrows another one, as in 近十年，
        限定 2015 到 2024 年.
    """
    named = [mention for mention, role in edits if role == "include"]
    whole: set[tuple[str | None, ...]] = {mention.values for mention in named}
    if len(whole) > 1 and not {item.cue for item in named} <= _BESIDE:
        raise ValueError("one period does not join the other")
    if interval and any(mention.cue == "added" for mention, _ in edits):
        whole.add((interval.start, interval.end))
    return whole


def _with_dates(
    interval: Interval | None,
    start: str | None,
    end: str | None,
    edits: Sequence[Edit],
):
    """Replace the given ends of the period in force."""
    try:
        return Interval(
            start=start or getattr(interval, "start", None),
            end=end or getattr(interval, "end", None),
        )
    except ValueError:
        if any(mention.cue not in {"from", "until"} for mention, _ in edits):
            raise
        # "Until 2015" replaces a period that starts in 2018.
        return Interval(start=start, end=end)


def _joined_periods(periods: Collection[tuple[str | None, ...]]):
    """Join periods that fit one search interval.

    :raises ValueError: for a gap. Joining 2018 and 2020 would also
        search 2019.
    """

    def days(period: tuple[str | None, ...]):
        start, end = period
        return (
            date_bounds(start)[0] if start else 0,
            date_bounds(end)[1] if end else date.max.toordinal(),
        )

    first, *others = sorted(periods, key=days)
    for period in others:
        if days(period)[0] > days(first)[1] + 1:
            raise ValueError("the search holds one period")
        last = max(first, period, key=lambda item: days(item)[1])
        first = first[0], last[1]
    return first


def _check_limits(edits: Sequence[Edit]):
    """Refuse edits that contradict a kept or lifted limit.

    格式照舊，也要 CSV adds a format. "Anywhere in Taipei" first lifts the
    limit and then sets a new one.
    """
    roles = {role for item, role in edits if not _keeps_file(item, role)}
    if "keep" in roles and not roles <= {"keep", "also", "exclude"}:
        raise ValueError("the turn keeps a restriction and changes it")
    lifts = [
        mention.cue == "any"
        for mention, role in edits
        if mention.cue == "any" or role not in {"remove", "exclude"}
    ]
    if lifts != sorted(lifts, reverse=True):
        raise ValueError("the turn sets a restriction and then lifts it")


def _edit_files(
    field: str,
    condition: type[Group],
    state: SearchState,
    edits: Sequence[Edit],
):
    wanted = [m for m, role in edits if role not in {"remove", "exclude"}]
    waived = any(mention.cue == "any" for mention, _ in edits)
    group = _with_values(
        None if waived else getattr(state, field), edits, condition
    )
    if not all(_satisfied(group, *edit) for edit in edits):
        raise ValueError("the edits contradict each other")
    if group and any(mention.cue == "together" for mention in wanted):
        required = {mention.values for mention in wanted}
        if required != {(value,) for value in group.include}:
            raise ValueError("only some of the values are required at once")
        group = condition.model_validate({**group.model_dump(), "mode": "all"})
    return {field: group}


def _with_values(
    group: Group | None,
    edits: Sequence[Edit],
    condition: type[Group],
):
    """Replace the required values once, then edit in written order."""
    replaced = any(role == "only" for _, role in edits)
    kept = None if replaced else group
    include: dict[str, None] = dict.fromkeys(getattr(kept, "include", ()))
    exclude: dict[str, None] = dict.fromkeys(getattr(group, "exclude", ()))
    for mention, role in edits:
        target = {"exclude": exclude, "remove": None}.get(role, include)
        others = [side for side in (include, exclude) if side is not target]
        for side in others:
            for value in mention.values:
                side.pop(value, None)
        if target is not None:
            target.update(dict.fromkeys(mention.values))
    if not (include or exclude):
        return None
    return condition.model_validate(
        {
            "mode": getattr(kept, "mode", "any"),
            "include": list(include),
            "exclude": list(exclude),
        }
    )


def _satisfied(
    group: Group | None,
    mention: Mention,
    role: str,
):
    include = {*getattr(group, "include", ())}
    exclude = {*getattr(group, "exclude", ())}
    if role == "remove":
        return not {*mention.values} & (include | exclude)
    return {*mention.values} <= (exclude if role == "exclude" else include)


def _edit_place(state: SearchState, edits: Sequence[Edit]):
    areas = {_area_key(*edit) for edit in edits if edit[1] != "remove"}
    if len({area.partition(":")[2] for area in areas}) > 1:
        raise ValueError("the search holds one area")
    lifted = any(mention.cue == "any" for mention, _ in edits)
    if areas and state.has_map_area and not lifted:
        raise ValueError("a drawn area stays until the user lifts it")
    # Two names of one area can differ in kind. A preference filters nothing,
    # so it comes last.
    for kind in ("near:", "county:"):
        areas = {area for area in areas if area.startswith(kind)} or areas
    area = areas.pop() if areas else None
    if (
        area
        and is_area_preference(area)
        and state.place == area.replace("prefer:", "county:")
    ):
        area = state.place
    placed = state.with_place(area)
    return {field: getattr(placed, field) for field in PLACE_FIELDS}


def _area_key(mention: Mention, role: str):
    # A name with several meanings has several values.
    ((kind, _, code),) = (value.partition(":") for value in mention.values)
    if kind == "county" and role == "near":
        kind = "near"
    elif role == "near" and kind != "radius":
        raise ValueError("only a town or county has neighbours")
    elif kind == "county" and mention.cue not in {
        "only",
        "refused_twice",
    }:
        # An area filters results only when the wording restricts them.
        kind = "prefer"
    area = supported_anchor(f"{kind}:{code}")
    if area is None:
        raise ValueError("unsupported area")
    return area


_EDITS = {
    "time": _edit_time,
    "formats": partial(_edit_files, "formats", FormatCondition),
    "extensions": partial(_edit_files, "extensions", ExtensionCondition),
    **{
        name: partial(_edit_files, name, CatalogCondition)
        for name in CATALOG_FIELDS
    },
    "place": _edit_place,
}


def _occurrences(text: str, topic: str):
    """Find the text as whole words; Han text has no word boundaries."""
    before = r"(?<![a-z0-9])" if text[:1].isascii() else ""
    after = r"(?![a-z0-9])" if text[-1:].isascii() else ""
    text = re.sub("[臺台]", "[臺台]", re.escape(text))
    return re.finditer(before + text + after, topic, re.I)


def _named_in(text: str, topic: str):
    return any(True for _ in _occurrences(text, topic))


def _without_conditions(
    topic: str,
    conditions: Sequence[Mention],
    named: Sequence[str],
    subject: str,
):
    """Drop the numbered conditions that the planner copied into the topic."""
    original = topic
    topic, boundary = _nearest_as_nearby(topic)
    shift = len(topic) - len(original)
    # Work from the right so that removing a condition leaves earlier
    # offsets intact. A planner's own topic has no question offsets.
    for mention in reversed(conditions):
        if mention.source != original:
            continue
        at = mention.span[0]
        if at >= boundary:
            at += shift
        for match in _copied(mention, topic, named, subject):
            if match.start() == at:
                before, after = _around(topic, match, mention.field)
                topic = f"{before} {after}"
                break
    # Match again each time, because nearby words go with a condition.
    while copied := [
        (match, mention.field)
        for mention in conditions
        if mention.source != original
        for match in _copied(mention, topic, named, subject)
    ]:
        before, after = _around(topic, *copied[-1])
        topic = f"{before} {after}"
    return cues._EDGE_FILLER.sub("", " ".join(topic.split()))


def _without_signed_lists(
    topic: str, slots: Mapping[str, Mention], roles: Mapping[str, str]
):
    """A connector between two filters belongs to neither subject."""
    original = topic
    conditions = [
        item
        for key, item in slots.items()
        if roles.get(key, "unsure") not in _NAMED_ROLES
    ]
    for first, last in reversed(list(pairwise(conditions))):
        if first.run != last.run or first.source != original:
            continue
        start, end = first.span[1], last.span[0]
        if (
            first.signed
            or last.signed
            or FORMAT_LABEL.search(original[: first.span[0]])
        ):
            topic = topic[:start] + " " * (end - start) + topic[end:]
    return topic


def _copied(
    mention: Mention,
    topic: str,
    named: Sequence[str],
    subject: str = "",
    *,
    inside: bool = False,
):
    """Find the phrase outside titles and named phrases, or inside a name.

    The place in 台中港 belongs to the topic even when it is also a condition,
    but 台中公廁 after a search for 公廁 only names the place.
    """
    kept = [match.span() for match in QUOTED_TITLE.finditer(topic)]
    for phrase in named:
        kept += [match.span() for match in _occurrences(phrase, topic)]
    joined = (r"\s?" if mention.text.isascii() else "") + r"(?!的)\w"
    for match in _occurrences(mention.text, topic):
        after = topic[match.end() :]
        name = (
            mention.field != "time"
            and not mention.signed
            and mention.cue not in {"any", "keep", "latest", "exclude"}
            and after.strip() != subject
            and re.match(joined, after)
            and _around(topic, match, mention.field)[1] == after
        )
        owned = any(a <= match.start() and match.end() <= b for a, b in kept)
        if not owned and bool(name) == inside:
            yield match


def _around(topic: str, match: re.Match[str], field: str):
    """Return the topic on both sides of a condition and its bound words."""
    before, after = topic[: match.start()], topic[match.end() :]
    if field == "time":
        prefix, suffix = open_bound_parts(before, after)
        before = before[: prefix.start()] if prefix else before
        after = after[suffix.end() :] if suffix else after
        after = after.removeprefix("的")
    elif field == "place":
        located = cues.without_distance(before + match[0])
        before = _EXCEPT.sub("", located.removesuffix(match[0]))
        after = _OUTSIDE.sub("", cues.without_distance(after))
    else:
        if field == "formats":
            before = FORMAT_LABEL.sub("", before)
        noun = rf"\s*{_FORMAT_SCOPE}|{_FORMAT_DESCRIPTION}"
        after = re.sub(noun, "", after, count=1, flags=re.I)
    return _PREPOSITION.sub("", before), after

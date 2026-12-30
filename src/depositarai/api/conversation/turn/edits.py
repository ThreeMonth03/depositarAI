"""Apply the edits of each condition together."""

from collections.abc import Collection, Mapping, Sequence
from datetime import date
from functools import partial
from itertools import pairwise

from depositarai.api.conversation.format_wording import _OR
from depositarai.api.conversation.places.coordinates import two_points
from depositarai.api.conversation.places.matching import supported_anchor
from depositarai.api.conversation.wire.catalog_edits import Group
from depositarai.api.conversation.wire.types import (
    PLACE_FIELDS,
    LunarTime,
    SearchState,
)
from depositarai.api.retrieval.schemas import (
    CatalogCondition,
    ExtensionCondition,
    FormatCondition,
)
from depositarai.api.shared.dates import Interval
from depositarai.catalog.choices import CATALOG_FIELDS
from depositarai.conditions.predicates import date_bounds
from depositarai.conditions.query import is_area_preference

from .mention_parts import Mention
from .roles import has_condition
from .topic_text import NAMED_ROLES

Edit = tuple[Mention, str]

_NOT_EXCLUDED = {"time", "place"}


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
            if slots[key].field == field
            and role not in NAMED_ROLES
            and not (slots[key].anchor and not slots[key].values)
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
    return (
        role == "remove"
        and mention.cue != "any"
        and has_condition(state, mention)
    )


# What the planner's "include" means beside such wording.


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
    # 臺中車站附近 is a part of 臺中, not the towns around it.
    if role == "near" and (anchor := mention.anchor):
        role = "near" if anchor.feature == anchor.name else "include"
    if kind == "county" and role == "near":
        kind = "near"
    elif (
        role == "near"
        and kind != "radius"
        and (kind != "near" or two_points(mention.text))
    ):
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

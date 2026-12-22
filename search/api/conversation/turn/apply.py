"""Apply the planner's roles to the committed search."""

import re
import unicodedata
from dataclasses import dataclass, replace
from functools import partial
from typing import Literal

from ...retrieval.schemas import (
    CatalogCondition,
    ExtensionCondition,
    FormatCondition,
)
from .. import cues
from ..calendar_masking import QUOTED_TITLE
from ..calendar_ranges import open_bound_parts
from ..file_grounding import _FORMAT_DESCRIPTION, _FORMAT_SCOPE
from ..mention_edits import _file_satisfied, apply_file_roles, apply_time_roles
from ..mention_slots import numbered_mentions
from ..notices import omitted_notice
from ..places import supported_anchor
from ..public_replies import MESSAGES
from ..wire_types import PLACE_FIELDS, LunarTime, SearchState
from .mentions import Mention
from .roles import SEARCH_KINDS, allowed_roles, holds
from .wording import YEARLESS

_PREPOSITION = re.compile(r"\b(?:around|as|at|for|from|in|of)\s+$", re.I)
# "order" sorts the results without limiting them.
Placement = Literal["state", "topic", "order", "notice"]
_TIME_EDITS = {"include": "single", "from": "start", "until": "end"}
_FILE_EDITS = {
    "include": "include_add",
    "also": "include_add",
    "only": "include_only",
    "exclude": "exclude",
    "remove": "withdraw",
}
# The topic keeps the phrase, even when its role is not applied.
_NAMED_ROLES = {"topic", "unsure"}
_KEPT_NAMES = {
    "time": ("time", "unapplied_time"),
    "formats": ("formats",),
    "extensions": ("extensions",),
    "language": ("language",),
    "place": PLACE_FIELDS,
}


@dataclass(frozen=True)
class Applied:
    state: SearchState
    notices: tuple[str, ...]
    # The one place that accounts for each numbered mention.
    placed: dict[str, Placement]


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
    slots = numbered_mentions(
        [_located(item, state, kind) for item in mentions]
    )
    if kind not in SEARCH_KINDS:
        return _applied(state, slots, roles, {})
    topic = unicodedata.normalize("NFKC", topic or "")
    # PDF 不限時間 is not a longer name that begins with PDF.
    waived = [
        mention
        for key, mention in slots.items()
        if mention.cue in {"any", "keep"} and roles.get(key) != "topic"
    ]
    topic = _without_conditions(topic, waived, (), state.topic)
    settled = _settled_roles(slots, roles, state, topic)
    named = [key for key, role in settled.items() if role in _NAMED_ROLES]
    subject = _without_conditions(
        topic,
        [mention for key, mention in slots.items() if key not in named],
        [slots[key].text for key in named],
        state.topic,
    )
    base, applied = _base(state, kind, slots, settled)
    draft, edited = _with_conditions(base, slots, settled)
    draft = _with_subject(draft, subject)
    if draft is None:
        return _applied(state, slots, roles, {}, MESSAGES["missing_topic"])
    kept: dict[str, Placement] = dict.fromkeys(applied + edited, "state")
    for key in named:
        used = any(_occurrences(slots[key].text, draft.topic))
        if settled[key] == "topic" and used:
            kept[key] = "topic"
    # A period answers how new the data must be, so it replaces the order.
    if not (draft.time or draft.unapplied_time):
        latest = (key for key, item in slots.items() if item.cue == "latest")
        kept = {**dict.fromkeys(latest, "order"), **kept}
    return _applied(draft, slots, roles, kept)


def _base(state, kind, slots, settled):
    """End the conditions in force, apart from those that the user keeps."""
    keeps = [key for key, role in settled.items() if role == "keep"]
    lifts = [
        key
        for key, role in settled.items()
        if slots[key].field == "all" and role == "remove"
    ]
    fields = [slots[key].field for key in keeps]
    if "all" in fields or kind == "refine" and not lifts:
        return state, keeps
    names = [name for field in fields for name in _KEPT_NAMES[field]]
    topic = state.topic if kind == "refine" else ""
    kept = {name: getattr(state, name) for name in names}
    return _updated(SearchState(topic=topic), kept), keeps + lifts


def _located(mention, state, kind):
    """Give 那附近 the area in force; 3月 has no year in a new search."""
    if kind == "new_search" and state.time and YEARLESS.match(mention.text):
        return replace(mention, values=())
    kind, _, code = (state.place or "").partition(":")
    nearby = mention.cue == "nearby" and not mention.values
    if nearby and kind in {"county", "prefer", "near"}:
        return replace(mention, values=(f"county:{code}",))
    return mention


def _applied(state, slots, roles, kept, *notices):
    """Name every mention that neither the search nor the topic kept."""
    placed = {key: kept.get(key, "notice") for key in slots}
    omitted = [
        ("排除 " if "exclude" in {mention.cue, roles.get(key)} else "")
        + mention.text
        for key, mention in slots.items()
        if key not in kept
    ]
    if omitted:
        notices = (*notices, omitted_notice(omitted))
    return Applied(state, notices, placed)


def _with_subject(draft, subject):
    """Search for the subject, or browse by the conditions alone."""
    if subject:
        return _updated(draft, {"topic": subject, "browse": False})
    if draft.topic:
        return draft
    if draft == SearchState():
        return None
    draft = _updated(draft, {"browse": True})
    kind, _, code = (draft.place or "").partition(":")
    # A list without a subject has no order of relevance to prefer a place.
    return draft.with_place(f"county:{code}") if kind == "prefer" else draft


def _with_conditions(state, slots, settled):
    """Edit each field at once, or leave it alone when its edits conflict."""
    applied = []
    for field, edit in _EDITS.items():
        chosen = {
            key: (slots[key], role)
            for key, role in settled.items()
            if slots[key].field == field and role not in _NAMED_ROLES
        }
        edits = [edit for edit in chosen.values() if edit[1] != "keep"]
        if not edits:
            continue
        try:
            _check_limits(list(chosen.values()))
            edited = _updated(state, edit(state, edits))
        except ValueError:
            continue
        if not any(_still_holds(edited, *item) for item in edits):
            state = edited
            applied.extend(chosen)
    return state, applied


def _still_holds(state, mention, role):
    return role == "remove" and mention.cue != "any" and holds(state, mention)


def _updated(state, patch):
    return SearchState.model_validate({**state.model_dump(), **patch})


def _settled_roles(slots, roles, state, topic):
    """Settle each role and keep a format in the topic when it is in a name.

    PDF readers are a subject. A role that also asks for PDF files then
    contradicts the topic, so it is not applied.
    """
    settled, texts = {}, []
    for key, mention in slots.items():
        if role := _settled_role(mention, roles.get(key), state):
            settled[key] = role
            if role == "topic":
                texts.append(mention.text)
    for key, mention in slots.items():
        if mention.field in {"formats", "extensions"} and (
            "topic" in allowed_roles(mention, state)
            and any(_copied(mention, topic, texts, state.topic, inside=True))
        ):
            agrees = settled.get(key, "topic") == "topic"
            settled[key] = "topic" if agrees else "unsure"
            texts.append(mention.text)
    return settled


def _settled_role(mention, role, state):
    """Return a role that can be applied, completed by a written bound."""
    if mention.cue == "keep":
        return "keep"
    if role not in {*allowed_roles(mention, state)} - {"unsure"}:
        return None
    if role == "topic" or mention.cue == "any":
        return role
    if role == "exclude" and mention.field in {"time", "place"}:
        return None
    if not mention.values and mention.cue != "lunar":
        return None
    written = {"nearby": "near", "from": "from", "until": "until"}
    return written.get(mention.cue, role) if role == "include" else role


def _edit_time(state, edits):
    lifted = any(role == "remove" for _, role in edits)
    wanted = [edit for edit in edits if edit[1] != "remove"]
    lunar = [mention for mention, _ in wanted if mention.cue == "lunar"]
    if lunar:
        if len(wanted) > 1:
            raise ValueError("a lunar date cannot join a civil period")
        text = LunarTime(calendar="lunar", text=lunar[0].text)
        return {"time": None, "unapplied_time": text}
    interval = apply_time_roles(
        None if lifted else state.time,
        [(item.values, _TIME_EDITS[role]) for item, role in wanted],
    )
    return {"time": interval, "unapplied_time": None}


def _check_limits(edits):
    """Refuse edits that contradict a kept or lifted limit.

    格式照舊，也要 CSV adds a format. "Anywhere in Taipei" first lifts the
    limit and then sets a new one.
    """
    roles = {role for _, role in edits}
    if "keep" in roles and not roles <= {"keep", "also", "exclude"}:
        raise ValueError("the turn keeps a restriction and changes it")
    lifts = [
        mention.cue == "any"
        for mention, role in edits
        if mention.cue == "any" or role not in {"remove", "exclude"}
    ]
    if lifts != sorted(lifts, reverse=True):
        raise ValueError("the turn sets a restriction and then lifts it")


def _edit_files(field, condition, state, edits):
    wanted = [m for m, role in edits if role not in {"remove", "exclude"}]
    waived = any(mention.cue == "any" for mention, _ in edits)
    group = apply_file_roles(
        None if waived else getattr(state, field),
        [(m.values, _FILE_EDITS[role]) for m, role in edits if m.cue != "any"],
        condition,
    )
    if not all(
        _file_satisfied(mention, _FILE_EDITS[role], group)
        for mention, role in edits
    ):
        raise ValueError("the edits contradict each other")
    if group and any(mention.cue == "together" for mention in wanted):
        required = {mention.values for mention in wanted}
        if required != {(value,) for value in group.include}:
            raise ValueError("only some of the values are required at once")
        group = condition.model_validate({**group.model_dump(), "mode": "all"})
    return {field: group}


def _edit_place(state, edits):
    areas = {_area_key(*edit) for edit in edits if edit[1] != "remove"}
    if len(areas) > 1:
        raise ValueError("the search holds one area")
    placed = state.with_place(areas.pop() if areas else None)
    return {field: getattr(placed, field) for field in PLACE_FIELDS}


def _area_key(mention, role):
    # A name with several meanings has several values.
    ((kind, _, code),) = (value.partition(":") for value in mention.values)
    if kind == "county" and role == "near":
        kind = "near"
    elif role == "near" and kind != "radius":
        raise ValueError("only a town or county has neighbours")
    elif kind == "county" and mention.cue != "only" and len(code) < 8:
        # A county filters results only when the wording restricts them.
        kind = "prefer"
    area = supported_anchor(f"{kind}:{code}")
    if area is None:
        raise ValueError("unsupported area")
    return area


_EDITS = {
    "time": _edit_time,
    "formats": partial(_edit_files, "formats", FormatCondition),
    "extensions": partial(_edit_files, "extensions", ExtensionCondition),
    "language": partial(_edit_files, "language", CatalogCondition),
    "place": _edit_place,
}


def _occurrences(text, topic):
    """Find the text as whole words; Han text has no word boundaries."""
    before = r"(?<![a-z0-9])" if text[:1].isascii() else ""
    after = r"(?![a-z0-9])" if text[-1:].isascii() else ""
    return re.finditer(before + re.escape(text) + after, topic, re.I)


def _without_conditions(topic, conditions, named, subject):
    """Drop the numbered conditions that the planner copied into the topic."""
    for mention in conditions:
        # Match again each time, because nearby words go with a condition.
        while copied := list(_copied(mention, topic, named, subject)):
            before, after = _around(topic, copied[-1], mention.field)
            topic = f"{before} {after}"
    return cues._EDGE_FILLER.sub("", " ".join(topic.split()))


def _copied(mention, topic, named, subject="", *, inside=False):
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
            and mention.cue not in {"any", "keep"}
            and after.strip() != subject
            and re.match(joined, after)
            and _around(topic, match, mention.field)[1] == after
        )
        owned = any(a <= match.start() and match.end() <= b for a, b in kept)
        if not owned and bool(name) == inside:
            yield match


def _around(topic, match, field):
    """Return the topic on both sides of a condition and its bound words."""
    before, after = topic[: match.start()], topic[match.end() :]
    if field == "time":
        prefix, suffix = open_bound_parts(before, after)
        before = before[: prefix.start()] if prefix else before
        after = after[suffix.end() :] if suffix else after
    elif field == "place":
        located = cues.without_distance(before + match[0])
        before = located.removesuffix(match[0])
        after = cues.without_distance(after)
    else:
        noun = rf"\s*{_FORMAT_SCOPE}|{_FORMAT_DESCRIPTION}"
        after = re.sub(noun, "", after, count=1, flags=re.I)
    return _PREPOSITION.sub("", before), after

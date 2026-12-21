"""Reduce typed mention roles to executable edits on committed conditions."""

import unicodedata
from dataclasses import dataclass

from pydantic import ValidationError

from search.planning.predicates import date_bounds

from ..retrieval.schemas import ExtensionCondition, FormatCondition
from ..shared.dates import Interval
from . import cues
from .calendar_masking import DATE_CLAUSE, QUOTED_TITLE, catalog_date_clause
from .calendar_ranges import (
    coverage_bound,
    excludes_period,
    stated_range_parts,
)
from .check.file_polarity import (
    format_subjects,
    optional_members,
    slot_conflict_polarity,
)
from .check.time_cues import BOUND_EDIT
from .condition_edits import MAX_CONDITION_YEAR, MIN_CONDITION_YEAR
from .file_grounding import (
    cross_field_alternatives,
    required_format_edit,
    split_clauses,
)
from .mention_read import condition_mentions
from .mention_slots import (
    Mention,
    MentionRole,
    checked_roles,
    numbered_mentions,
)
from .time import relative_literals, resolve_relative

_INCLUDE = {"include_add", "include_only"}
_FILE_EDITS = _INCLUDE | {"exclude", "withdraw"}
_TIME_EDITS = {"start", "end", "single"}


@dataclass(frozen=True)
class SlotEdits:
    query: str
    entries: tuple[tuple[Mention, MentionRole], ...]

    @classmethod
    def from_proposal(cls, text, output):
        if isinstance(output, dict) and output.get("mention_roles"):
            return cls.read(
                text.original_query, text.mentions, output["mention_roles"]
            )
        return None

    @classmethod
    def read(cls, query, mentions, roles):
        roles = checked_roles(mentions, roles)
        return cls(
            unicodedata.normalize("NFKC", query),
            tuple(
                (mention, roles[key])
                for key, mention in numbered_mentions(mentions).items()
            ),
        )

    @property
    def fields(self):
        return frozenset(mention.field for mention, _ in self.entries)

    def unassigned_text(self):
        """Give legacy disclosure only the operands it still owns."""
        return _mask(self.query, [mention for mention, _ in self.entries])

    def file_residual(self, text):
        """Keep typed file mentions out of both legacy file facets."""
        fields = self.fields - {"time"}
        if not fields:
            return text
        query = unicodedata.normalize("NFKC", text)
        if query == self.query:
            mentions = [m for m, _ in self.entries if m.field in fields]
        else:
            mentions = [
                m for m in condition_mentions(query) if m.field in fields
            ]
        return _mask(query, mentions)

    def time_guard_text(self):
        # A negative cue before a file operand cannot negate a later date.
        text = self.query
        for mention, slot in self.entries:
            if mention.field != "time" and slot.role in _FILE_EDITS:
                start, end = mention.span
                mask = " " * (end - start - 1) + ","
                text = text[:start] + mask + text[end:]
        return text

    def for_field(self, field):
        return [
            (mention, slot.role)
            for mention, slot in self.entries
            if mention.field == field
        ]


def _mask(query, mentions):
    for mention in reversed(mentions):
        start, end = mention.span
        query = query[:start] + " " * (end - start) + query[end:]
    return query


def apply_file_roles(previous, entries, condition):
    """Replace inclusions once, then apply member edits in written order."""
    replace_include = any(role == "include_only" for _, role in entries)
    include = dict.fromkeys(
        () if replace_include or not previous else previous.include
    )
    exclude = dict.fromkeys(previous.exclude if previous else ())
    for values, role in entries:
        if role in _INCLUDE:
            include.update(dict.fromkeys(values))
            _remove(exclude, values)
        elif role == "exclude":
            _remove(include, values)
            exclude.update(dict.fromkeys(values))
        elif role == "withdraw":
            _remove(include, values)
            _remove(exclude, values)
    if not (include or exclude):
        return None
    return condition(
        mode=previous.mode if previous and not replace_include else "any",
        include=list(include),
        exclude=list(exclude),
    )


def _remove(group, values):
    for value in values:
        group.pop(value, None)


def apply_time_roles(previous, entries):
    """Set specified endpoints together and keep any untouched endpoint."""
    starts = {
        values[0] for values, role in entries if role in {"start", "single"}
    }
    ends = {values[1] for values, role in entries if role in {"end", "single"}}
    if len(starts) > 1 or len(ends) > 1:
        raise ValueError("multiple edits of the same coverage endpoint")
    if not (starts or ends):
        return previous
    return Interval(
        start=next(iter(starts), getattr(previous, "start", None)),
        end=next(iter(ends), getattr(previous, "end", None)),
    )


def apply_slots(plan, request, slots, *, block_time, block_files):
    """Use legacy validators only on the facets outside the typed edits."""
    state = request.state
    patch, missed = {}, []
    for field in ("formats", "extensions", "time"):
        if field not in slots.fields:
            continue
        entries = slots.for_field(field)
        if field == "time":
            time_patch, labels = _slot_time_patch(
                plan, request, slots, entries, block_time
            )
            patch.update(time_patch)
        else:
            group, labels = _checked_files(
                state, slots.query, field, entries, block_files
            )
            patch[field] = _file_patch(group)
        missed.extend(labels)
    return plan.__class__.model_validate(
        {**plan.model_dump(), **patch}
    ), missed


def _file_patch(group):
    if group is None:
        return "clear"
    return {
        "include": {"mode": group.mode, "values": group.include}
        if group.include
        else "clear",
        "exclude": group.exclude or "clear",
    }


def _slot_time_patch(plan, request, slots, entries, blocked):
    previous = request.state.time
    interval, labels = _checked_time(
        previous, slots.time_guard_text(), entries, blocked
    )
    operation = "set" if interval else "keep"
    if (
        plan.time_op == "clear"
        and cues.before_final_time_clear(slots.query) is not None
    ):
        interval, operation = None, "clear"
    elif plan.relative_time:
        interval, relative_misses = _slot_relative_time(
            plan.relative_time, request, slots, entries, interval
        )
        operation = "set" if interval else "keep"
        labels.extend(relative_misses)
    if interval == previous and plan.action == "refine" and operation == "set":
        interval, operation = None, "keep"
    return {
        "time": interval,
        "time_op": operation,
        "relative_time": None,
        "lunar_time": None,
        "period_selection": None,
    }, labels


def _slot_relative_time(relative, request, slots, entries, interval):
    if not any(
        role in _TIME_EDITS or role == "excluded" for _, role in entries
    ):
        context = request.context.model_dump() if request.context else None
        try:
            relative_bounds = resolve_relative(
                relative, context, slots.unassigned_text()
            )
            return Interval.model_validate(relative_bounds), []
        except (ValueError, OverflowError):
            pass
    return interval, relative_literals(slots.unassigned_text())


def _checked_files(state, query, field, entries, blocked):
    kind = FormatCondition if field == "formats" else ExtensionCondition
    previous = getattr(state, field)
    blocked = blocked or cross_field_alternatives(query)
    edits, missed = _file_member_roles(query, field, entries, blocked)
    try:
        return apply_file_roles(previous, edits, kind), missed
    except ValidationError:
        missed.extend(
            label
            for mention, role in entries
            if role in _FILE_EDITS
            for label in _file_labels(mention, role)
        )
        return previous, missed


def _file_member_roles(query, field, entries, blocked):
    optional = optional_members(query, field)
    subjects = format_subjects(query) if field == "formats" else ()
    required = (
        set((required_format_edit(query) or {}).get("values", ()))
        if field == "formats"
        else set()
    )
    edits, missed = [], []
    for mention, role in entries:
        start, end = mention.span
        polarity = slot_conflict_polarity(query[:start], query[end:])
        values = set(mention.values)
        veto = _file_veto(role, values, polarity, optional, subjects)
        if veto or blocked and role in _FILE_EDITS:
            missed.extend(_file_labels(mention, veto or role))
        elif role not in _FILE_EDITS and values.intersection(required):
            missed.extend(_file_labels(mention, "include_only"))
        else:
            edits.append((mention.values, role))
    return edits, missed


def _file_veto(role, values, polarity, optional, subjects):
    if role in _FILE_EDITS and (
        values.intersection(optional) or values.intersection(subjects)
    ):
        return role
    if polarity == "withdraw" and role != "withdraw":
        return polarity
    if polarity == "exclude" and role != "exclude":
        return polarity
    return None


def _file_labels(mention, role):
    prefix = "." if mention.field == "extensions" else ""
    noun = "格式" if mention.field == "formats" else "副檔名"
    if role == "withdraw":
        return [f"撤回{noun} {prefix}{value}" for value in mention.values]
    if role == "exclude":
        prefix = "排除 " + prefix
    return [prefix + value for value in mention.values]


def _checked_time(previous, query, entries, blocked):
    edits, missed = [], []
    endpoint_roles = _written_endpoints(query, entries)
    for mention, role in entries:
        expected = _time_guard(query, mention, endpoint_roles)
        if expected == "excluded" or role == "excluded":
            missed.append("排除 " + mention.text)
        elif expected in {"start", "end"} and role != expected:
            missed.append(_time_label(mention, expected))
        elif role in _TIME_EDITS:
            if blocked or expected == "title" or not _supported_date(mention):
                missed.append(_time_label(mention, role))
            else:
                edits.append((mention, role))
    try:
        candidate = apply_time_roles(
            previous, [(mention.values, role) for mention, role in edits]
        )
    except ValueError:
        return previous, missed + [_time_label(m, r) for m, r in edits]
    return candidate, missed


def _written_endpoints(query, entries):
    if len(entries) != 2:
        return {}
    ranges = [bounds for _, _, bounds in stated_range_parts(query) if bounds]
    if len(ranges) != 1:
        return {}
    lows, highs = ranges[0]
    (first, _), (last, _) = entries
    if not (first.values and last.values):
        return {}
    if (
        date_bounds(first.values[0])[0] == date_bounds(lows)[0]
        and date_bounds(last.values[1])[1] == date_bounds(highs)[1]
    ):
        return {first.span: "start", last.span: "end"}
    return {}


def _time_guard(query, mention, endpoint_roles):
    start, end = mention.span
    before, after = query[:start], query[end:]
    if catalog_date_clause(before, after) or any(
        match.start() <= start
        and end <= match.end()
        and match[0][1:-1].strip() != mention.text
        for match in QUOTED_TITLE.finditer(query)
    ):
        return "title"
    if _excluded_date(query, mention):
        return "excluded"
    if mention.span in endpoint_roles:
        return endpoint_roles[mention.span]
    if bound := coverage_bound(before, after):
        return "end" if bound[0] else "start"
    clause = (
        DATE_CLAUSE.split(before)[-1]
        + mention.text
        + DATE_CLAUSE.split(after, maxsplit=1)[0]
    )
    if edit := BOUND_EDIT.fullmatch(clause.strip(" .!?。")):
        return (
            "start"
            if edit["start"] or edit["first"] or edit["begin"]
            else "end"
        )
    return None


def _excluded_date(query, mention):
    start, end = mention.span
    if excludes_period(query[:start], query[end:]):
        return True
    for clause in list(split_clauses(query))[::2]:
        if mention.text not in clause:
            continue
        for before, after, bounds in stated_range_parts(clause):
            if (
                bounds
                and excludes_period(before, after)
                and any(value in mention.values for value in bounds)
            ):
                return True
    return False


def _supported_date(mention):
    return bool(mention.values) and all(
        MIN_CONDITION_YEAR <= int(value[:4]) <= MAX_CONDITION_YEAR
        for value in mention.values
    )


def _time_label(mention, role):
    if role not in {"start", "end"} or not mention.values:
        return mention.text
    end = role == "end"
    side = "終點" if end else "起點"
    return f"設定涵蓋期間{side}為 {mention.values[end]}"


def finish_slot_plan(plan, slots):
    """Publish the checked edits without the generation-only roles."""
    if slots is None:
        return plan
    decisions = plan.decisions
    if decisions:
        updates = {}
        if "time" in slots.fields:
            updates["time"] = None
        if slots.fields & {"formats", "extensions"}:
            updates["format"] = None
        decisions = decisions.model_copy(update=updates)
    return plan.model_copy(
        update={"mention_roles": {}, "decisions": decisions}
    )


def missing_roles(slots, state):
    """Check the typed operands against the published state."""
    for mention, slot in slots.entries:
        role = slot.role
        if role in {"subject", "title"} and (
            mention.text.casefold() not in state.topic.casefold()
        ):
            yield mention.text
        elif role in _FILE_EDITS:
            if not _file_satisfied(
                mention, role, getattr(state, mention.field)
            ):
                yield from _file_labels(mention, role)
        elif role in _TIME_EDITS and not _time_satisfied(
            mention, role, state.time
        ):
            yield _time_label(mention, role)


def _file_satisfied(mention, role, condition):
    include = set(getattr(condition, "include", ()))
    exclude = set(getattr(condition, "exclude", ()))
    values = set(mention.values)
    if role in _INCLUDE:
        return values <= include
    if role == "exclude":
        return values <= exclude
    return not values.intersection(include | exclude)


def _time_satisfied(mention, role, interval):
    if not (interval and mention.values):
        return False
    return all(
        actual and date_bounds(actual)[index] == date_bounds(expected)[index]
        for index, (actual, expected) in enumerate(
            zip((interval.start, interval.end), mention.values, strict=True)
        )
        if role == "single" or role == ("start", "end")[index]
    )

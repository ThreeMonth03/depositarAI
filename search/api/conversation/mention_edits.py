"""Reduce typed mention roles to executable edits on committed conditions."""

import re
import unicodedata
from dataclasses import dataclass, replace
from itertools import pairwise

from pydantic import ValidationError

from search.planning.predicates import date_bounds

from ..retrieval.schemas import ExtensionCondition, FormatCondition
from ..shared.dates import Interval
from . import cues
from . import notices as condition_notices
from .calendar_masking import DATE_CLAUSE, QUOTED_TITLE, catalog_date_clause
from .calendar_ranges import (
    PERIOD_REPLACEMENT,
    coverage_bound,
    excludes_period,
    stated_range_parts,
)
from .check.file_polarity import (
    file_polarities,
    format_subjects,
    grounded_file_roles,
    optional_members,
    slot_conflict_polarity,
    suffix_operation,
    widening_format_members,
)
from .check.time import ground_lunar_time
from .check.time_cues import BOUND_EDIT, excludes_range, negated_range
from .civil_dates import date_edit_text, references_period, stated_month_ranges
from .condition_edits import MAX_CONDITION_YEAR, MIN_CONDITION_YEAR
from .file_edits import FormatConflict, FormatEdit, apply_format_edit
from .file_grounding import (
    cross_field_alternatives,
    required_format_edit,
    required_together,
    split_clauses,
)
from .mention_read import all_condition_mentions
from .mention_slots import (
    MAX_MENTION_SLOTS,
    Mention,
    MentionRole,
    checked_roles,
    mention_signature,
    numbered_mentions,
)
from .time import relative_literals, resolve_relative
from .turn_replies import TurnResponse

_INCLUDE = {"include_add", "include_only"}
_FILE_EDITS = _INCLUDE | {"exclude", "withdraw"}
_COVERAGE_ROLES = {"start", "end", "single"}
_TIME_EDITS = _COVERAGE_ROLES | {"withdraw"}

# Adjacent cues can rule out a bare date without proving either endpoint.
_BOUND_CLAUSE = re.compile(rf"{DATE_CLAUSE.pattern}|\n|\bbut\b|但是?", re.I)
_PERIOD_REPLACEMENT_PREFIX = re.compile(rf"^{PERIOD_REPLACEMENT}\b\s*", re.I)
_DATE_GAP = r"(?:\s|[年月]|\b(?:the|year)\b)*"
_BOUND_LIKE_PREFIX = re.compile(
    r"(?:(?<![找看查得收])到|至|自|[從从]|截[至止]|早[於于]|晚[於于]|最早|最晚"
    r"|\b(?:to|till|by|(?:pre|post)[-–—]?|(?:earlier|later|newer|older)\s+than"
    r"|ending\s+in|(?:start|beginn)ing(?:\s+(?:on|in|from))?"
    r"|(?:starts?|started|begins?)\s+(?:on|in|from)|available\s+from"
    r"|since|after|before|until|through|as\s+(?:of|early\s+as|late\s+as))"
    r"(?:\s+(?:the\s+)?(?:start|beginning|end|close)\s+of)?"
    rf"){_DATE_GAP}$",
    re.I,
)
_BOUND_LIKE_SUFFIX = re.compile(
    rf"{_DATE_GAP}(?:(?:[初底末]\s*)?(?:[以之][前後后來来]|[前後后]"
    r"|起|[開开]始|[為为]止|至今|迄今"
    r"|[到至]\s*(?:[現现]在|今[天日年]|目前|[當当]前|最近|近[期年]))"
    r"|[-–—]\s*present\b"
    r"|\b(?:(?:to|(?:up\s+)?through|until|till)\s+"
    r"(?:the\s+)?(?:present|date|now|today)|onwards?"
    r"|(?:or|and)\s+(?:earlier|later|older|newer|before|after|beyond|up))\b)",
    re.I,
)
_FROM_PREFIX = re.compile(rf"\bfrom{_DATE_GAP}$", re.I)
_FROM_CONTINUATION = re.compile(
    rf"{_DATE_GAP}\b(?:on|onwards?|to|until|through)\b",
    re.I,
)
_COMPOUND_PERIOD_SUFFIX = re.compile(
    r"\s*(?:年\s*)?(?:前\s*(?:[後后半]|"
    r"[0-9零〇○一二三四五六七八九十百千兩两]+\s*(?:[個个]\s*)?[季月])"
    r"|[後后]\s*半|之?前\s*(?:或|[還还]是)\s*之?[後后])"
)
_COMPOUND_PERIOD_PREFIX = re.compile(
    r"\bbefore\s+(?:and|or)\s+after\s*$", re.I
)


@dataclass(frozen=True)
class SlotEdits:
    query: str
    entries: tuple[tuple[Mention, MentionRole], ...]
    overflow: tuple[Mention, ...] = ()
    coverage_envelope: bool = False
    format_withdrawals: frozenset[str] = frozenset()
    paired_formats: frozenset[str] = frozenset()
    scoped_withdrawals: tuple[tuple[str, str, str], ...] = ()

    @classmethod
    def from_proposal(cls, text, output, previous_formats, limits):
        if isinstance(output, dict) and (
            output.get("mention_signature") or output.get("mention_roles")
        ):
            if output.get("mention_signature") != mention_signature(
                text.mentions
            ):
                raise ValueError("worker and engine mentions differ")
            if text.mentions or output.get("mention_roles"):
                slots = cls.read(
                    text.original_query,
                    text.mentions,
                    output.get("mention_roles"),
                ).with_file_roles(pending=bool(text.pending))
                slots = slots.with_format_withdrawals(previous_formats, output)
                slots = slots.with_grounded_time_roles()
                if limits.time:
                    return replace(
                        slots,
                        coverage_envelope=True,
                        paired_formats=frozenset(
                            c.format for c in limits.choices
                        ),
                    )
                return slots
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
            all_condition_mentions(query)[MAX_MENTION_SLOTS:],
        )

    @property
    def fields(self):
        return frozenset(mention.field for mention, _ in self.entries)

    def unassigned_text(self, state):
        """Keep unresolved slots visible to literal disclosure."""
        accounted = [
            mention
            for mention, slot in self.entries
            if self.satisfied(mention, slot.role, state)
        ]
        # Check overflow separately against the committed legacy edits.
        return _mask(self.query, [*accounted, *self.overflow])

    def satisfied(self, mention, role, state):
        if role in {"subject", "title"}:
            return _topic_accounts_for(mention, state.topic)
        if role in _FILE_EDITS and mention.field != "time":
            if (
                mention.field == "formats"
                and role in _INCLUDE
                and (set(mention.values) <= self.paired_formats)
            ):
                return True
            return _file_satisfied(
                mention,
                role,
                getattr(state, mention.field),
                self.withdrawal_groups(mention.field),
            )
        if role in _TIME_EDITS:
            return _time_satisfied(
                mention, role, state, self.coverage_envelope
            )
        return False

    def file_residual(self, text, *, fields=None):
        """Keep typed file mentions out of both legacy file facets."""
        fields = self.fields - {"time"} if fields is None else fields
        if not fields:
            return text
        query = unicodedata.normalize("NFKC", text)
        if query == self.query:
            mentions = [m for m, _ in self.entries if m.field in fields]
            mentions.extend(m for m in self.overflow if m.field in fields)
        else:
            mentions = [
                m for m in all_condition_mentions(query) if m.field in fields
            ]
        return _mask(query, mentions)

    def time_guard_text(self):
        # A negative cue before a file operand cannot negate a later date.
        text = self.query
        for mention, slot in self.entries:
            if mention.field != "time" and slot.role in _FILE_EDITS:
                for start, end in mention.spans:
                    mask = " " * (end - start - 1) + ","
                    text = text[:start] + mask + text[end:]
        return text

    def for_field(self, field):
        return [
            (mention, slot.role)
            for mention, slot in self.entries
            if mention.field == field
        ]

    def with_grounded_time_roles(self):
        """Use the written shape for both time edits and disclosure."""
        entries = self.for_field("time")
        if not entries:
            return self
        query = self.time_guard_text()
        endpoints = _written_endpoints(query, entries)
        return replace(
            self,
            entries=tuple(
                (mention, _ground_time_role(query, mention, slot, endpoints))
                for mention, slot in self.entries
            ),
        )

    def withdrawal_groups(self, field):
        return {
            value: group
            for target, value, group in self.scoped_withdrawals
            if target == field
        }

    def with_file_roles(self, *, pending):
        fields = {
            field: grounded_file_roles(self.query, field, pending=pending)
            for field in self.fields - {"time"}
        }
        entries, withdrawals = [], []
        for mention, slot in self.entries:
            if not (edits := fields.get(mention.field)) or not mention.values:
                entries.append((mention, slot))
                continue
            roles = {}
            for value in mention.values:
                role, group = edits.get(value, (slot.role, None))
                effective = _grounded_member_role(role, slot.role)
                roles.setdefault(effective, []).append(value)
                if group:
                    withdrawals.append((mention.field, value, group))
            entries.extend(
                (
                    replace(mention, values=tuple(values)),
                    MentionRole(role=role),
                )
                for role, values in roles.items()
            )
        return replace(
            self, entries=tuple(entries), scoped_withdrawals=tuple(withdrawals)
        )

    def with_format_withdrawals(self, previous, output):
        """Resolve named cancellations before applying or disclosing slots."""
        if not previous:
            return self
        negative, named = file_polarities(self.query, "formats")
        saved = set(previous.include + previous.exclude)
        widened = widening_format_members(self.query) or set()
        named.update(widened.intersection(previous.include) - negative)
        withdrawn = named - saved | named & _permitted_withdrawals(
            previous, saved, output
        )
        if not withdrawn:
            return self

        entries, overflow = [], []
        for mention, slot in self.entries:
            removed, remaining = _split_format_withdrawal(mention, withdrawn)
            if remaining:
                entries.append((remaining, slot))
            if removed:
                entries.append((removed, MentionRole(role="withdraw")))
        for mention in self.overflow:
            removed, remaining = _split_format_withdrawal(mention, withdrawn)
            if remaining:
                overflow.append(remaining)
            if removed:
                entries.append((removed, MentionRole(role="withdraw")))
        return replace(
            self,
            entries=tuple(entries),
            overflow=tuple(overflow),
            format_withdrawals=frozenset(withdrawn),
        )


def _grounded_member_role(role, proposed):
    if role == "include_add" and proposed in _INCLUDE:
        return proposed
    return role


def _permitted_withdrawals(previous, saved, output):
    decision = (output.get("decisions") or {}).get("format") or {}
    edit = output.get("formats", "keep")
    if decision.get("operation") in {"clear", "relax"} or (
        not decision and edit == "keep"
    ):
        return saved
    try:
        after = apply_format_edit(
            previous,
            FormatEdit.model_validate(edit)
            if isinstance(edit, dict)
            else edit,
        )
    except (FormatConflict, ValidationError):
        return set()
    return saved - set(after.include + after.exclude if after else ())


def _split_format_withdrawal(mention, withdrawn):
    if mention.field != "formats" or withdrawn.isdisjoint(mention.values):
        return None, mention
    removed = tuple(value for value in mention.values if value in withdrawn)
    remaining = tuple(
        value for value in mention.values if value not in withdrawn
    )
    return replace(mention, values=removed), (
        replace(mention, values=remaining) if remaining else None
    )


def _mask(query, mentions):
    chars = list(query)
    for mention in mentions:
        for start, end in mention.spans:
            chars[start:end] = " " * (end - start)
    return "".join(chars)


def _topic_accounts_for(mention, topic):
    text = mention.text.casefold()
    prefix = r"(?<![a-z0-9])" if re.match(r"[a-z0-9]", text) else ""
    suffix = r"(?![a-z0-9])" if re.search(r"[a-z0-9]$", text) else ""
    topic = unicodedata.normalize("NFKC", topic).casefold()
    return bool(re.search(prefix + re.escape(text) + suffix, topic))


def apply_file_roles(previous, entries, condition, withdrawals=None):
    """Replace inclusions once, then apply member edits in written order."""
    replace_include = any(role == "include_only" for _, role in entries)
    include = dict.fromkeys(
        () if replace_include or not previous else previous.include
    )
    exclude = dict.fromkeys(previous.exclude if previous else ())
    exclusion_only = {
        value
        for value, group in (withdrawals or {}).items()
        if group == "exclude"
    }
    for values, role in entries:
        if role in _INCLUDE:
            include.update(dict.fromkeys(values))
            _remove(exclude, values)
        elif role == "exclude":
            _remove(include, values)
            exclude.update(dict.fromkeys(values))
        elif role == "withdraw":
            _remove(include, set(values) - exclusion_only)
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
    if any(role == "withdraw" for _, role in entries):
        if starts or ends:
            raise ValueError("cannot withdraw and set coverage together")
        return None
    if len(starts) > 1 or len(ends) > 1:
        raise ValueError("multiple edits of the same coverage endpoint")
    if not (starts or ends):
        return previous
    return Interval(
        start=next(iter(starts), getattr(previous, "start", None)),
        end=next(iter(ends), getattr(previous, "end", None)),
    )


def check_slot_conditions(plan, request, inputs, notices, response, limits):
    slots = inputs.slots
    if plan.lunar_time and "time" in slots.fields:
        plan = ground_lunar_time(plan, request, inputs.request, response)
        if isinstance(plan, TurnResponse):
            return plan
    calendar = inputs.calendar
    plan, missed = _apply_slots(
        plan,
        request,
        slots,
        limits,
        block_time=bool(
            cross_field_alternatives(slots.query)
            or calendar.reason
            and not calendar.excluded_range
            or calendar.lunar_date
        ),
    )
    if limits.time:
        plan = limits.apply(plan, request.state, slots.format_withdrawals)
    if missed:
        notices.append(condition_notices.omitted_notice(missed))
    return plan, notices


def _apply_slots(plan, request, slots, limits, *, block_time):
    """Use legacy validators only on the facets outside the typed edits."""
    state = request.state
    patch, missed = {}, []
    for field in ("formats", "extensions", "time"):
        if field not in slots.fields:
            continue
        entries = slots.for_field(field)
        if field == "time" and limits.choices:
            continue
        if field == "time":
            time_patch, labels = _slot_time_patch(
                plan, request, slots, entries, block_time
            )
            patch.update(time_patch)
        else:
            group, labels = _checked_files(state, slots, field, entries)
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
    if plan.lunar_time:
        return {}, []
    previous = request.state.time
    interval, labels, withdrawn = _checked_time(
        previous, slots.time_guard_text(), entries, blocked
    )
    operation = "clear" if withdrawn else "set" if interval else "keep"
    if (
        plan.time_op == "clear"
        and cues.before_final_time_clear(slots.query) is not None
    ):
        interval, operation = None, "clear"
    elif plan.relative_time and not withdrawn:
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
                relative,
                context,
                _mask(slots.query, [m for m, _ in slots.entries]),
            )
            return Interval.model_validate(relative_bounds), []
        except (ValueError, OverflowError):
            pass
    return interval, relative_literals(slots.query)


def _checked_files(state, slots, field, entries):
    query = slots.query
    kind = FormatCondition if field == "formats" else ExtensionCondition
    previous = getattr(state, field)
    blocked = cross_field_alternatives(query)
    if field == "formats" and slots.paired_formats:
        entries = [
            (m, role)
            for m, role in entries
            if role not in _INCLUDE
            or not slots.paired_formats.issuperset(m.values)
        ]
    edits, missed = _file_member_roles(
        slots, field, entries, blocked, previous
    )
    try:
        group = apply_file_roles(
            previous, edits, kind, slots.withdrawal_groups(field)
        )
        return _checked_file_mode(group, field, query), missed
    except ValidationError:
        missed.extend(
            label
            for mention, role in entries
            if role in _FILE_EDITS
            for label in _file_labels(mention, role)
        )
        return previous, missed


def _checked_file_mode(group, field, query):
    if not group or len(group.include) < 2:
        return group
    if field == "formats":
        together = required_together(query) == set(group.include)
    else:
        together = any(
            mode == "all"
            and operand
            and not operand[1]
            and {value.lstrip(".") for value in operand[0]}
            == set(group.include)
            for clause in split_clauses(query)
            for _, mode, operand in [suffix_operation(clause)]
        )
    return group.model_copy(update={"mode": "all"}) if together else group


def _file_member_roles(slots, field, entries, blocked, previous):
    query = slots.query
    optional = optional_members(query, field, final_edits=True)
    subjects = format_subjects(query) if field == "formats" else ()
    required = (
        set((required_format_edit(query) or {}).get("values", ()))
        if field == "formats"
        else set()
    )
    edits, missed = [], []
    withdrawn = file_polarities(query, field)[1] if field == "formats" else ()
    grounded_withdrawals = slots.format_withdrawals | (
        slots.withdrawal_groups(field).keys()
    )
    for mention, role in entries:
        if role == "withdraw" and grounded_withdrawals.issuperset(
            mention.values
        ):
            edits.append((mention.values, role))
            continue
        polarity = _file_member_polarity(query, mention, withdrawn)
        veto = _file_veto(
            mention, role, polarity, optional, subjects, previous
        )
        if veto or blocked and role in _FILE_EDITS:
            missed.extend(_file_labels(mention, veto or role))
        elif role not in _FILE_EDITS and required.intersection(mention.values):
            missed.extend(_file_labels(mention, "include_only"))
        else:
            edits.append((mention.values, role))
    return edits, missed


def _file_member_polarity(query, mention, withdrawn):
    start, end = (
        mention.spans[-1] if mention.field == "formats" else mention.span
    )
    polarity = slot_conflict_polarity(query[:start], query[end:])
    if polarity != "exclude" and set(mention.values).intersection(withdrawn):
        return "withdraw"
    return polarity


def _file_veto(mention, role, polarity, optional, subjects, previous):
    values = set(mention.values)
    if polarity == "exclude" and role != "exclude":
        return polarity
    if role == "withdraw":
        satisfied = _file_satisfied(mention, role, previous)
        if polarity == "withdraw" or not satisfied:
            return None
    if role in _FILE_EDITS and (
        values.intersection(optional) or values.intersection(subjects)
    ):
        return role
    if polarity == "withdraw" and role != "withdraw":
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
    excluded = negated_range(query)
    for mention, role in entries:
        expected = _time_guard(query, mention, endpoint_roles)
        label = _time_role_omission(
            previous, query, mention, role, expected, excluded, blocked
        )
        if label:
            missed.append(label)
        elif role in _TIME_EDITS:
            edits.append((mention, role))
    return _apply_checked_time(previous, query, edits, missed)


def _time_role_omission(
    previous, query, mention, role, expected, excluded, blocked
):
    if role == "withdraw":
        if blocked or not _grounded_time_withdrawal(previous, query, mention):
            return mention.text
        return None
    if expected == "excluded" or role == "excluded":
        return excluded or "排除 " + mention.text
    if (
        expected in {"start", "end"}
        and role != expected
        and (role != "not_time" or not _open_bound(query, mention))
    ):
        return _time_label(mention, expected)
    if role in _TIME_EDITS and (
        blocked
        or expected in {"title", "ambiguous"}
        or not _supported_date(mention)
    ):
        return _time_label(mention, role)
    return None


def _apply_checked_time(previous, query, edits, missed):
    try:
        candidate = apply_time_roles(
            previous, [(mention.values, role) for mention, role in edits]
        )
    except ValueError:
        if not _replaces_with_open_bound(query, edits):
            return (
                previous,
                missed + [_time_label(m, r) for m, r in edits],
                False,
            )
        ((mention, role),) = edits
        candidate = apply_time_roles(None, [(mention.values, role)])
    return (
        candidate,
        list(dict.fromkeys(missed)),
        any(role == "withdraw" for _, role in edits),
    )


def _replaces_with_open_bound(query, edits):
    if len(edits) != 1:
        return False
    ((mention, role),) = edits
    return (
        role in {"start", "end"}
        and _open_bound(query, mention)
        and references_period(query)
    )


def _open_bound(query, mention):
    start, end = mention.span
    return bool(coverage_bound(query[:start], query[end:]))


def _grounded_time_withdrawal(previous, query, mention):
    if not previous or not mention.values:
        return False
    start, end = mention.span
    clause = (
        DATE_CLAUSE.split(query[:start])[-1]
        + DATE_CLAUSE.split(query[end:], maxsplit=1)[0]
    )
    return cues.clears_time(" ".join(clause.split())) and any(
        value
        and date_bounds(value)[side] == date_bounds(mention.values[side])[side]
        for side, value in enumerate((previous.start, previous.end))
    )


def _written_endpoints(query, entries):
    mentions = [mention for mention, _ in entries]
    endpoints = {}
    for index, (first, last) in enumerate(pairwise(mentions)):
        if not (first.values and last.values):
            continue
        start = mentions[index - 1].span[1] if index else 0
        tail = mentions[index + 2 :]
        end = tail[0].span[0] if tail else len(query)
        if _written_range(query[start:end], first, last):
            endpoints.update({first.span: "start", last.span: "end"})
    return {
        mention.span: endpoints[mention.span]
        for mention, role in entries
        if role in _COVERAGE_ROLES and mention.span in endpoints
    }


def _written_range(text, first, last):
    days = date_bounds(first.values[0])[0], date_bounds(last.values[1])[1]
    return any(
        days == (date_bounds(bounds[0])[0], date_bounds(bounds[1])[1])
        for _, _, bounds in stated_range_parts(text)
        if bounds
    ) or days in stated_month_ranges(text)


def _ground_time_role(query, mention, slot, endpoints):
    if (
        mention.field != "time"
        or slot.role not in _COVERAGE_ROLES
        or not _supported_date(mention)
    ):
        return slot
    expected = _time_guard(query, mention, endpoints)
    if expected in ("start", "end") and (
        mention.span in endpoints or _open_bound(query, mention)
    ):
        return MentionRole(role=expected)
    if expected is None and not _near_time_bound(query, mention):
        return MentionRole(role="single")
    return slot


def _near_time_bound(query, mention):
    start, end = mention.span
    before = date_edit_text(_BOUND_CLAUSE.split(query[:start])[-1].strip())
    before = _PERIOD_REPLACEMENT_PREFIX.sub("", before, count=1)
    after = _BOUND_CLAUSE.split(query[end:], maxsplit=1)[0]
    return bool(
        _BOUND_LIKE_PREFIX.search(before)
        or _BOUND_LIKE_SUFFIX.match(after)
        or _FROM_PREFIX.search(before)
        and _FROM_CONTINUATION.match(after)
    )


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
    if _COMPOUND_PERIOD_PREFIX.search(before) or _COMPOUND_PERIOD_SUFFIX.match(
        after
    ):
        return "ambiguous"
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
                and excludes_range(before, after)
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
        update={
            "mention_roles": {},
            "mention_signature": None,
            "decisions": decisions,
        }
    )


def missing_roles(slots, state):
    """Check the typed operands against the published state."""
    time_query = slots.time_guard_text()
    endpoints = _written_endpoints(time_query, slots.for_field("time"))
    for mention, slot in slots.entries:
        role = slot.role
        if slots.satisfied(mention, role, state) or (
            role != "withdraw" and _reported_as_lunar(mention, state)
        ):
            continue
        if role in {"subject", "title"}:
            yield mention.text
        elif role in _FILE_EDITS and mention.field != "time":
            yield from _file_labels(mention, role)
        elif mention.field == "time":
            expected = _time_guard(time_query, mention, endpoints)
            if label := _missing_time_role(
                time_query, mention, role, expected
            ):
                yield label
        elif mention.field == "extensions":
            yield from _missing_bare_extensions(
                slots.query, mention, state.extensions
            )
    for mention in slots.overflow:
        yield from _missing_overflow(mention, state)


def _reported_as_lunar(mention, state):
    return (
        mention.field == "time"
        and state.unapplied_time is not None
        and mention.text
        in unicodedata.normalize("NFKC", state.unapplied_time.text)
    )


def _missing_overflow(mention, state):
    if mention.field == "time":
        if not (
            _reported_as_lunar(mention, state)
            or _covered_period(mention.values, state.time)
        ):
            yield (
                condition_notices.period_label(*mention.values)
                if mention.values
                else mention.text
            )
        return
    condition = getattr(state, mention.field)
    applied = set(getattr(condition, "include", ())) | set(
        getattr(condition, "exclude", ())
    )
    prefix = "." if mention.field == "extensions" else ""
    for value in mention.values:
        if value not in applied:
            yield prefix + value


def _covered_period(values, interval):
    if not (interval and values):
        return False
    low, high = interval.compile()
    return (
        low <= date_bounds(values[0])[0] and date_bounds(values[1])[1] <= high
    )


def _missing_time_role(query, mention, role, expected):
    if expected in {"start", "end"} and role in {"start", "end", "single"}:
        return _time_label(mention, expected)
    if role in _TIME_EDITS and (expected != "excluded" or role == "withdraw"):
        return _time_label(mention, role)
    if role == "not_time" and expected == "title":
        start, end = mention.span
        if catalog_date_clause(query[:start], query[end:]):
            return mention.text
    return None


def _missing_bare_extensions(query, mention, current):
    if mention.text.startswith("."):
        return
    required = set(mention.values) - optional_members(query, "extensions")
    for value in sorted(required - set(getattr(current, "include", ()))):
        yield "." + value


def _file_satisfied(mention, role, condition, withdrawals=None):
    include = set(getattr(condition, "include", ()))
    exclude = set(getattr(condition, "exclude", ()))
    values = set(mention.values)
    if role in _INCLUDE:
        return values <= include
    if role == "exclude":
        return values <= exclude
    withdrawals = withdrawals or {}
    return all(
        (value not in include or withdrawals.get(value) == "exclude")
        and value not in exclude
        for value in values
    )


def _time_satisfied(mention, role, state, coverage_envelope):
    interval = state.time
    if role == "withdraw":
        return interval is None and state.unapplied_time is None
    if not (interval and mention.values):
        return False
    if coverage_envelope and interval.start and interval.end:
        return (
            date_bounds(interval.start)[0] <= date_bounds(mention.values[0])[0]
            and date_bounds(interval.end)[1]
            >= date_bounds(mention.values[1])[1]
        )
    return all(
        actual and date_bounds(actual)[index] == date_bounds(expected)[index]
        for index, (actual, expected) in enumerate(
            zip((interval.start, interval.end), mention.values, strict=True)
        )
        if role == "single" or role == ("start", "end")[index]
    )

"""Reconcile the planner's format members with the turn's own reading."""

import re

from pydantic import ValidationError

from ...retrieval.schemas import ExtensionCondition, FormatCondition
from .. import cues, extract
from ..file_edits import (
    MAX_FORMAT_VALUES,
    FormatConflict,
    FormatEdit,
    IncludeEdit,
    apply_format_edit,
    canonical_format_edit,
)
from ..file_grounding import (
    checked_file_groups,
    cross_field_alternatives,
    exclusion_clauses,
    format_evidence,
    format_parse_within_budget,
    format_replacement,
    literal_format_patch,
    required_format_edit,
    stated_format_operands,
    stated_formats,
    ungrounded_extensions,
    ungrounded_formats,
)
from ..wire_types import TurnRequest
from .file_polarity import (
    file_polarities,
    file_polarity_misses,
    format_subjects,
    formats_excepted_from_negation,
    listed_with,
    optional_formats,
)
from .suffix_edits import literal_suffix_patch, suffix_operation

_LABEL_NAME = re.compile(r"[A-Z][A-Z0-9]*")


def fill_file_groups(proposed, fallback, model):
    if proposed == "keep":
        return fallback
    if fallback == "keep" or proposed == "clear":
        return proposed
    groups = {
        name: getattr(fallback, name, fallback)
        if getattr(proposed, name) == "keep"
        else getattr(proposed, name)
        for name in ("include", "exclude")
    }
    return canonical_format_edit(model.model_validate(groups))


def _groups(edit):
    if not isinstance(edit, FormatEdit):
        return (), ()
    include = edit.include
    exclude = edit.exclude
    return (
        include.values if isinstance(include, IncludeEdit) else (),
        exclude if isinstance(exclude, list) else (),
    )


def turn_reading(query, topic):
    """Read named, positive, negated and withdrawn members of one turn."""
    rest = query
    if topic:
        rest = re.sub(re.escape(topic), " ", query, count=1, flags=re.I)
    topical = stated_formats(topic or "") - stated_formats(rest)
    negative, withdrawn = file_polarities(query, "formats")
    written, exclusions = stated_format_operands(query)
    allowed = formats_excepted_from_negation(query)
    if any(
        cue.lastgroup in {"clear", "replace"}
        for cue in exclusion_clauses(query)
    ):
        negative = exclusions
    _, superseded = format_evidence(query)
    written = set(written["values"]) if written else set()
    named = (
        (written | exclusions | negative | withdrawn | allowed)
        - topical
        - optional_formats(query)
        - superseded
    )
    if replacement := format_replacement(query):
        withdrawn |= named - planned_members(replacement)
    # The scoped cues distinguish adjoining members in older list parses.
    excluded = (negative or exclusions) & named - withdrawn - allowed
    return named, named - excluded - withdrawn, excluded, withdrawn


def _restored(values, committed, names):
    kept = [value for value in values if value not in names]
    kept += [
        value for value in committed if value in names and value not in kept
    ]
    return "keep" if not kept or kept == list(committed) else kept


def planned_members(edit):
    return {value for group in _groups(edit) for value in group}


def named_misses(labels):
    return {name for label in labels for name in _LABEL_NAME.findall(label)}


def without_members(edit, state, names):
    """Keep the committed polarity for members withheld from an edit."""
    include, exclude = _groups(edit)
    if not {*include, *exclude} & names:
        return edit
    groups = edit.model_dump()
    if set(include) & names:
        values = _restored(include, state.include if state else (), names)
        groups["include"] = (
            {**groups["include"], "values": values}
            if isinstance(values, list)
            else values
        )
    if set(exclude) & names:
        groups["exclude"] = _restored(
            exclude, state.exclude if state else (), names
        )
    return canonical_format_edit(FormatEdit.model_validate(groups))


def contradicted(edit, state, query, topic):
    """Keep committed membership where the turn's cues contradict the edit."""
    include, exclude = _groups(edit)
    if not (include or exclude):
        return edit, []
    _, positive, negative, withdrawn = turn_reading(query, topic)
    committed = state.exclude if state else []
    blocked = sorted(set(include) & (negative | withdrawn))
    inverted = sorted(
        value
        for value in exclude
        if value in withdrawn or value in positive and value not in committed
    )
    if not (blocked or inverted):
        return edit, []
    edit = without_members(edit, state, set(blocked) | set(inverted))
    retained = set(state.include if state else ()) & set(inverted)
    if (
        retained
        and isinstance(edit, FormatEdit)
        and isinstance(edit.include, IncludeEdit)
    ):
        values = sorted({*edit.include.values, *retained})
        edit = edit.model_copy(
            update={
                "include": edit.include.model_copy(update={"values": values})
            }
        )
    misses = [*blocked, *(f"排除格式 {value}" for value in inverted)]
    return edit, misses


def rescued(edit, state, query, topic, skip=()):
    """Apply literal members the edit leaves out, or name them."""
    if edit == "clear":
        return edit, []
    named, positive, excluded, withdrawn = turn_reading(query, topic)
    try:
        current = apply_format_edit(state, edit)
    except FormatConflict:
        return edit, []
    include = list(current.include) if current else []
    exclude = list(current.exclude) if current else []
    stated = named_misses(skip) | planned_members(edit)
    included = set(state.include if state else ())
    committed = included | set(state.exclude if state else ())
    subjects = format_subjects(query)
    # A negated committed inclusion may mean removal or exclusion.
    held = excluded & included - stated - (included - set(include))
    added = sorted(excluded - stated - included - set(exclude))
    joined = (
        positive - stated - committed - set(exclude) - set(include) - subjects
    )
    unlisted = joined - listed_with(query, stated | committed)
    joined = sorted(joined - unlisted)
    dropped = withdrawn & {*include, *exclude} - stated
    unread = named - stated - committed - positive - excluded - withdrawn
    misses = sorted(unread - subjects | held | unlisted)
    if not (added or joined or dropped):
        return edit, misses
    include = [v for v in include if v not in dropped] + joined
    exclude = [v for v in exclude if v not in dropped] + added
    if max(len(include), len(exclude)) > MAX_FORMAT_VALUES:
        return edit, [*misses, *joined, *added, *sorted(dropped)]
    mode = current.mode if current and current.include else "any"
    groups = {
        "include": {"mode": mode, "values": include} if include else "clear",
        "exclude": exclude or "clear",
    }
    return canonical_format_edit(FormatEdit.model_validate(groups)), misses


def ground_early_files(plan, state, query):
    """Ground file groups supplied by pre-planner routes."""
    if cross_field_alternatives(query):
        return plan.model_copy(
            update={"formats": "keep", "extensions": "keep"}
        ), []
    sources = (query,)
    omitted = []
    for field, check, kind in (
        ("formats", ungrounded_formats, FormatCondition),
        ("extensions", ungrounded_extensions, ExtensionCondition),
    ):
        original = getattr(plan, field)
        known = checked_file_groups(plan, state, sources, field)
        value = getattr(known, field)
        if check(known, state, sources) or file_polarity_misses(
            value, query, field
        ):
            value = "keep"
        if original != value:
            omitted.extend(
                _early_file_misses(state, field, kind, original, value)
            )
        plan = plan.model_copy(update={field: value})
    return plan, omitted


def _early_file_misses(state, field, kind, original, value):
    previous = getattr(state, field)
    try:
        expected = apply_format_edit(previous, original, kind)
        actual = apply_format_edit(previous, value, kind)
    except FormatConflict:
        return []
    label = "格式" if field == "formats" else "副檔名"
    misses = []
    for group, action in (("include", "納入"), ("exclude", "排除")):
        proposed = set(getattr(expected, group, ()))
        retained = set(getattr(actual, group, ()))
        if added := proposed - retained:
            misses.append(f"{action}{label} {' / '.join(sorted(added))}")
        if removed := retained - proposed:
            misses.append(f"撤回{action}{label} {' / '.join(sorted(removed))}")
    return misses


def _file_clause_patch(clause, state, field):
    clause = re.sub(r"^(?:另外|另請|另请)\s*", "", clause)
    if field == "extensions":
        return literal_suffix_patch(clause, state)
    if target := cues.condition_switch_target(clause):
        clause = f"改成 {target}"
    edit = literal_format_patch(clause, state)
    if edit is not None:
        return edit
    if replacement := format_replacement(clause, allow_other_clauses=True):
        return replacement
    if written := required_format_edit(clause):
        return FormatEdit(include=IncludeEdit(**written), exclude="keep")
    return None


def _commit_file_clauses(query, field):
    for clause in extract.query_clauses(query):
        if field == "formats" or suffix_operation(clause)[2]:
            yield clause
        else:
            yield from extract.file_edit_clauses(clause)


def apply_file_clauses(query, base, field, kind):
    current = getattr(base, field)
    state, missed = base, []
    for clause in _commit_file_clauses(query, field):
        try:
            edit = _file_clause_patch(clause, state, field)
            if edit is None:
                continue
            result = apply_format_edit(getattr(state, field), edit, kind)
        except (FormatConflict, ValidationError):
            missed.append(clause)
        else:
            state = state.model_copy(update={field: result})
    if (
        state.formats == base.formats
        and field == "formats"
        and base.has_search
    ):
        text = extract.read_text(TurnRequest(query=query, state=base))
        if edit := extract.read_planning_value(text.dated_replacement):
            try:
                return apply_format_edit(current, edit), missed
            except FormatConflict:
                missed.append(query)
    return getattr(state, field), missed


def commit_file_group(query, base, plan, proposed, field):
    """Recover a file facet only when an early route left it untouched."""
    if getattr(plan, field) != "keep":
        return proposed, []
    if not format_parse_within_budget(query) or cross_field_alternatives(
        query
    ):
        return proposed, []
    kind = FormatCondition if field == "formats" else ExtensionCondition
    recovered, missed = apply_file_clauses(query, base, field, kind)
    if recovered and file_polarities(query, field)[0].intersection(
        recovered.include
    ):
        return proposed, missed
    return recovered, missed

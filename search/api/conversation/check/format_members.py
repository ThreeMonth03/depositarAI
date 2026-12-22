"""Reconcile the planner's format members with the turn's own reading."""

import re

from ...retrieval.schemas import ExtensionCondition, FormatCondition
from .. import extract
from .. import notices as condition_notices
from ..file_edits import (
    MAX_FORMAT_VALUES,
    ExtensionEdit,
    ExtensionInclude,
    FormatConflict,
    FormatEdit,
    IncludeEdit,
    apply_format_edit,
    canonical_format_edit,
    remove_excluded_inclusion,
)
from ..file_grounding import (
    checked_file_groups,
    checked_format_edit,
    exclusion_clauses,
    file_request_residual,
    format_evidence,
    format_replacement,
    group_commands,
    narrow_adjacent_format_inclusion,
    only_file_format,
    required_format_edit,
    stated_format_edit,
    stated_format_mode,
    stated_format_operands,
    stated_formats,
    ungrounded_extensions,
    ungrounded_formats,
    unsupported_format_only,
    without_file_description,
)
from ..time import time_only
from .file_polarity import (
    explicit_only_formats,
    file_polarities,
    format_subjects,
    formats_excepted_from_negation,
    grounded_names,
    listed_with,
    negative_suffix_formats,
    optional_members,
    suffix_names,
    unnamed_file_negation,
)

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
    if isinstance(edit, str):
        return (), ()
    include = edit.include
    exclude = edit.exclude
    return (
        include.values if not isinstance(include, str) else (),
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
        - format_subjects(query)
        - optional_members(query, "formats")
        - superseded
    )
    if replacement := format_replacement(query):
        withdrawn |= named - planned_members(replacement)
    # The scoped cues distinguish adjoining members in older list parses.
    excluded = (negative or exclusions) & named - withdrawn - allowed
    return named - excluded - withdrawn, excluded, withdrawn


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
    return canonical_format_edit(type(edit).model_validate(groups))


def clear_is_topic_or_nonrequirement(plan, query):
    decision = getattr(plan.decisions, "format", None)
    subject = getattr(plan.decisions, "subject", None)
    return bool(
        decision
        and decision.operation == "clear"
        and (
            subject
            and decision.text in subject.text
            or re.search(r"\b(?:do not|don't) require\b", query, re.I)
        )
    )


def grounded_members(edit, request, sources, quote, field, topic):
    """Withhold only the contradicted or unsupported members of a proposal."""
    include, exclude = map(set, _groups(edit))
    if not (include or exclude):
        return edit, []
    state = getattr(request.state, field)
    named_in, named_out = grounded_names(request, sources, quote, field)
    if (
        field == "formats"
        and topic
        and (not quote or quote in topic)
        and (topic != sources[0] or file_request_residual(sources[0]) is None)
    ):
        rest = re.sub(re.escape(topic), " ", sources[0], count=1, flags=re.I)
        topical = stated_formats(topic) - stated_formats(rest)
        named_in -= topical
        named_out -= topical
    positive, negative, withdrawn = member_reading(sources[0], topic, field)
    if field == "formats":
        negative |= negative_suffix_formats(sources[0])
    blocked = include - named_in | include & (negative | withdrawn)
    inverted = exclude - named_out | exclude & (
        (positive - set(getattr(state, "exclude", ()))) | withdrawn
    )
    prefix = "" if field == "formats" else "."
    misses = [f"{prefix}{v}" for v in sorted(blocked)]
    misses += [f"排除 {prefix}{v}" for v in sorted(inverted)]
    return without_members(edit, state, blocked | inverted), misses


def member_reading(query, topic, field):
    if field == "formats":
        return turn_reading(query, topic)
    negative, withdrawn = file_polarities(query, field)
    positive = suffix_names(query) - optional_members(query, field)
    return positive - negative - withdrawn, negative, withdrawn


def rescued(edit, state, query, topic, skip=(), *, suffix=False, protected=()):
    """Account for omitted members using the same rules for both fields."""
    if edit == "clear":
        return edit, []
    kind = ExtensionCondition if suffix else FormatCondition
    model = ExtensionEdit if suffix else FormatEdit
    prefix = "." if suffix else ""
    field = "extensions" if suffix else "formats"
    positive, negative, withdrawn = member_reading(query, topic, field)
    try:
        current = apply_format_edit(state, edit, kind)
    except FormatConflict:
        return edit, []
    include = list(getattr(current, "include", ()))
    exclude = list(getattr(current, "exclude", ()))
    blocked = (
        {label.rsplit(".", 1)[-1] for label in skip}
        if suffix
        else named_misses(skip)
    )
    planned = planned_members(edit)
    previous = set(getattr(state, "include", ()))
    held = negative & previous - planned - set(exclude)
    added = negative - planned - held - set(exclude) - blocked
    joined = positive - planned - set(include) - set(exclude) - blocked
    if suffix:
        unlisted = set()
    else:
        unlisted = joined - listed_with(query, planned | previous)
    dropped = withdrawn & {*include, *exclude}
    operand = getattr(edit, "include", None)
    mode = getattr(operand, "mode", getattr(current, "mode", "any"))
    includes, include_misses = _rescue_group(
        include,
        joined - unlisted,
        dropped,
        "include",
        prefix,
        _rescueable_list(query, include, state, field, "include", protected),
    )
    excludes, exclude_misses = _rescue_group(
        exclude,
        added,
        dropped,
        "exclude",
        prefix,
        _rescueable_list(query, exclude, state, field, "exclude", protected),
    )
    names = [f"{prefix}{value}" for value in sorted(held | unlisted)]
    names.extend(include_misses + exclude_misses)
    if (includes, excludes) == (include, exclude):
        return edit, names
    return canonical_format_edit(
        model.model_validate(
            {
                "include": {"mode": mode, "values": includes}
                if includes
                else "clear",
                "exclude": excludes or "clear",
            }
        )
    ), names


def written_groups(edit):
    return tuple(
        group
        for group in ("include", "exclude")
        if getattr(edit, group, edit) != "keep"
    )


def _rescueable_list(query, before, state, field, group, protected):
    if group not in protected:
        return None
    previous = set(getattr(state, "include", ())) | set(
        getattr(state, "exclude", ())
    )
    return listed_with(query, before, field) - previous


def _rescue_group(before, added, dropped, group, prefix, listed):
    if listed is None:
        after, overflow = _complete_group(before, added, dropped)
        return after, [prefix + value for value in sorted(overflow)]
    # A written withdrawal of this member takes precedence over an inclusion
    # in the proposed group, including a member copied from the prior group.
    after, overflow = _complete_group(before, added & listed, dropped)
    label_prefix = ("排除 " if group == "exclude" else "") + prefix
    return after, [
        label_prefix + value for value in sorted(added - listed | overflow)
    ]


def require_suffix_mode(edit, literal):
    """Apply a written all-of requirement for the same grounded members."""
    required = getattr(getattr(literal, "plan", None), "extensions", None)
    group = getattr(required, "include", None)
    operand = getattr(edit, "include", None)
    if (
        isinstance(group, ExtensionInclude)
        and group.mode == "all"
        and isinstance(operand, ExtensionInclude)
        and set(group.values) == set(operand.values)
    ):
        return edit.model_copy(
            update={"include": operand.model_copy(update={"mode": "all"})}
        )
    return edit


def _complete_group(before, added, dropped):
    values = [value for value in before if value not in dropped]
    ordered = sorted(added - set(values))
    room = MAX_FORMAT_VALUES - len(values)
    return values + ordered[:room], set(ordered[room:])


def _file_quote(plan):
    decision = getattr(plan.decisions, "format", None)
    if decision and decision.operation == "set":
        return None if unnamed_file_negation(decision.text) else decision.text
    return None


def check_formats(plan, request, sources):
    query = sources[0]
    if clear_is_topic_or_nonrequirement(plan, query):
        return plan.model_copy(update={"formats": "keep"}), []
    if plan.formats == "clear" and not group_commands(sources, "formats"):
        plan = plan.model_copy(update={"formats": "keep"})
    if narrowed := narrow_adjacent_format_inclusion(
        plan, request.state, sources
    ):
        return narrowed, []
    state = request.state.formats
    edit, blocked = grounded_members(
        without_members(plan.formats, state, format_subjects(query)),
        request,
        sources,
        _file_quote(plan),
        "formats",
        plan.topic,
    )
    plan = plan.model_copy(update={"formats": edit})
    checked = checked_file_groups(
        plan,
        request.state,
        sources,
        "formats",
        affirmative_formats=formats_excepted_from_negation(query),
    )
    if (
        getattr(edit, "include", None) == "clear"
        and state
        and state.include
        and set(state.include) <= file_polarities(query, "formats")[1]
    ):
        checked = checked.model_copy(update={"formats": edit})
    checked = stated_format_mode(checked, sources)
    recovered, missed = _recover_formats(checked, request, sources, blocked)
    return recovered, missed


def _recover_formats(plan, request, sources, skip=()):
    query, state, edit = sources[0], request.state.formats, plan.formats
    partial = not isinstance(edit, FormatEdit) or "keep" in (
        edit.include,
        edit.exclude,
    )
    protected = written_groups(edit)
    _, alternatives = format_evidence(query)
    if partial and (
        not skip or edit != "keep" or not _file_quote(plan) or alternatives
    ):
        literal = _literal_format_fallback(
            plan.model_copy(update={"formats": "keep"}), request, sources
        )
        if literal is None:
            return plan, [condition_notices.UNAPPLIED_FORMAT]
        filled, _ = grounded_members(
            literal.formats, request, sources, None, "formats", plan.topic
        )
        filled = without_members(filled, state, named_misses(skip))
        edit = fill_file_groups(edit, filled, FormatEdit)
        edit = _without_excluded_inclusion(edit, state)
    edit, named = rescued(
        edit, state, query, plan.topic, skip, protected=protected
    )
    return plan.model_copy(update={"formats": edit}), named


def _without_excluded_inclusion(edit, state):
    if not (
        isinstance(edit, FormatEdit)
        and isinstance(edit.exclude, list)
        and edit.include == "keep"
        and state
    ):
        return edit
    parts = edit.model_dump()
    remove_excluded_inclusion(parts, state, parts["exclude"])
    return FormatEdit.model_validate(parts)


def _literal_format_fallback(plan, request, sources):
    query = sources[0]
    written = required_format_edit(query) or stated_format_operands(query)[0]
    if not written and plan.topic == query:
        written = stated_format_edit(query, include_standard=True)
    if not written and len(sources) > 1 and only_file_format(sources[1]):
        written = stated_format_edit(sources[1], include_standard=True)
    if written:
        _, negative, withdrawn = turn_reading(query, plan.topic)
        written["values"] = sorted(
            set(written["values"]) - negative - withdrawn
        )
    if written and written["values"]:
        edit = FormatEdit(include=IncludeEdit(**written), exclude="keep")
        plan = plan.model_copy(update={"formats": edit})
    edited = checked_file_groups(plan, request.state, sources, "formats")
    if checked := checked_format_edit(edited, request.state, sources):
        return stated_format_mode(checked, sources)
    return None


_FILE_ONLY_WRAPPER = re.compile(
    r"(?:(?:could|can|would) you |please )?"
    r"(?:restrict|limit|set|change) (?:the )?(?:file )?format to .+"
    r"|只(?:提供|給|给|要)下載格式[為为].+?(?:的)?[資资]料[。？?]?",
    re.I,
)


def ground_condition_only(plan, request, text):
    if not request.state.has_search or request.pending:
        return None
    subject = plan.decisions.subject if plan.decisions else None
    if (
        plan.action == "refine"
        and not plan.topic
        and (subject is None or subject.operation == "keep")
    ):
        return None
    values = explicit_only_formats(text.original_query)
    if not values or len(values) > MAX_FORMAT_VALUES:
        return None
    # The complete wrapper also covers wording the generic filter reader
    # leaves unclassified, such as a final 的 after a format name.
    if not extract.read_planning_value(
        text.filter_only
    ) and file_request_residual(text.original_query) not in {"", "的"}:
        return None
    decisions = plan.decisions
    if decisions:
        decisions = decisions.model_copy(
            update={"subject": None, "format": None}
        )
    return plan.model_copy(
        update={
            "action": "refine",
            "topic": None,
            "topic_zh": None,
            "browse": False,
            "decisions": decisions,
            "formats": FormatEdit(
                include=IncludeEdit.model_validate(
                    {"mode": "any", "values": sorted(values)}
                ),
                exclude="keep",
            ),
        }
    )


def condition_only_plan(plan, request, fallback_topic, open_subject):
    topic = plan.topic
    if topic and not (
        time_only(topic)
        or stated_formats(topic)
        and not without_file_description(topic)
        or unsupported_format_only(topic)
    ):
        return plan
    if (
        topic
        and not _FILE_ONLY_WRAPPER.fullmatch(request.query)
        and not open_subject(request.query)
        and (
            (residual := fallback_topic(request.query))
            and residual != topic
            and extract.coverage_subject(residual, browse=True)
        )
    ):
        return plan
    if not (topic or plan.browse):
        return plan
    previous = request.state.has_search
    decisions = plan.decisions
    if decisions:
        decisions = decisions.model_copy(update={"subject": None})
    return plan.model_copy(
        update={
            "action": "refine" if previous else "new_search",
            "topic": None,
            "topic_zh": None,
            "browse": not previous,
            "decisions": decisions,
        }
    )


def ordered_file_plan(
    plan, request, sources, field, apply_clauses, replacement_patch
):
    commands = group_commands(sources, field)
    if not commands:
        return None
    checker = (
        ungrounded_formats if field == "formats" else ungrounded_extensions
    )
    if (
        not isinstance(getattr(plan, field), str)
        and not (field == "extensions" and "clear" in commands.values())
        and "keep" not in commands.values()
        and (len(commands) > 1 or not checker(plan, request.state, sources))
    ):
        return None
    include, exclude = map(set, _groups(getattr(plan, field)))
    negative, withdrawn = file_polarities(sources[0], field)
    if include & negative | (include | exclude) & withdrawn:
        return None
    base = request.state
    kind = FormatCondition if field == "formats" else ExtensionCondition
    result, missed = apply_clauses(sources[0], base, field, kind)
    unchanged = result == getattr(base, field)
    clears_suffix = field == "extensions" and set(commands.values()) == {
        "clear"
    }
    if missed or unchanged and not clears_suffix:
        return checked_file_groups(plan, base, sources, field)
    model = FormatEdit if field == "formats" else ExtensionEdit
    operand = replacement_patch(getattr(base, field), result)
    if isinstance(operand, dict):
        operand = model.model_validate(operand)
    return plan.model_copy(update={field: operand})

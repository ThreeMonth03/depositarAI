"""Check proposed formats and extensions against Read and prior state."""

import re
import unicodedata
from dataclasses import dataclass
from typing import Literal

from pydantic import ValidationError

from ...retrieval.schemas import ExtensionCondition, FormatCondition
from .. import cues, extract
from .. import notices as condition_notices
from ..calendar import date_operand
from ..civil_dates import stated_civil_periods
from ..commit import (
    ChoiceTurn,
    PreparedTurn,
    closed_replacement_period,
)
from ..extract import read_planning_value as _read_value
from ..file_edits import (
    ExtensionEdit,
    ExtensionInclude,
    FormatConflict,
    FormatEdit,
    IncludeEdit,
    apply_format_edit,
    canonical_format_edit,
)
from ..file_grounding import (
    _affirmative_format_text,
    checked_file_groups,
    checked_format_edit,
    cross_field_alternatives,
    discard_mistaken_format_extensions,
    exclusion_clauses,
    extension_filter_operand,
    file_format_filter,
    file_request_residual,
    file_request_words,
    format_addition,
    format_parse_within_budget,
    format_removal,
    format_replacement,
    group_commands,
    literal_format_patch,
    names_extension,
    omitted_file_formats,
    only_file_format,
    request_extension_operand,
    required_format_edit,
    stated_format_edit,
    stated_format_exclusions,
    stated_format_operands,
    stated_formats,
    ungrounded_extensions,
    unsupported_format_only,
    without_file_description,
)
from ..planner_models import TurnPlan
from ..time import without_named_year_coverage
from ..wire_types import SearchState, TurnRequest
from . import format_members
from . import place as place_check
from . import time as time_check
from .file_polarity import (
    file_polarities,
    format_subjects,
    suffix_operation,
    unnamed_file_negation,
    widening_format_members,
)

_OPEN_SUBJECT = re.compile(
    r"(?:主[題题]|[題题]材)(?:不[限拘]|都可以|皆可)|"
    r"(?:不[限拘]|(?:沒有|没有|無|无)(?:特定|指定)?)(?:的?)(?:主[題题]|[題题]材)|"
    r"\b(?:no\s+(?:(?:particular|specific|preferred)\s+)?"
    r"(?:subject|topic)(?:\s+in mind)?|any\s+(?:subject|topic)"
    r"(?:\s+(?:is fine|will do))?|(?:subject|topic)\s+doesn['’]t matter)\b",
    re.I,
)


def initial_condition_browse(request, calendar, text):
    """Use literal filters when the first turn supplies no search subject."""
    clauses = _read_value(text.clauses)
    query = request.query
    if (
        request.state.has_search
        or request.pending
        or clauses.titled_lookup
        or clauses.defers_search
        or clauses.cues.value_question
        or format_subjects(query)
        or not format_parse_within_budget(query)
    ):
        return None
    base = TurnPlan(
        action="new_search",
        browse=True,
        topic=None,
        time_op="keep",
        time=None,
        formats="keep",
        reason="none",
    )
    if plan := date_and_format_search(request, base, calendar, text):
        return PreparedTurn(plan=plan, calendar=calendar)
    return None


def browse_formats(clause, state, plan):
    try:
        if edit := literal_format_patch(clause, state):
            return plan.model_copy(update={"formats": edit}), []
        if stated := stated_format_edit(clause, include_standard=True):
            names = format_subjects(clause)
            stated["values"] = [v for v in stated["values"] if v not in names]
            if not stated["values"]:
                return plan, []
            edit = FormatEdit(include=IncludeEdit(**stated), exclude="keep")
            candidate = plan.model_copy(update={"formats": edit})
            if checked := checked_format_edit(candidate, state, (clause,)):
                omitted = omitted_file_formats(clause)
                return checked, [
                    condition_notices.omitted_notice(omitted)
                ] if omitted else []
    except (ValidationError, FormatConflict):
        pass
    return plan, [condition_notices.omitted_notice([clause])]


def browse_candidate(request, topic, text: extract.TextEvidence, browse_plan):
    clauses = _read_value(text.clauses)
    found = clauses.cues
    if (
        request.pending
        or request.state.topic
        or found.value_question
        or found.places
        or clauses.titled_lookup
        or clauses.defers_search
        or _read_value(text.raw_time_wording)
        or _read_value(text.raw_relative)
        or format_subjects(request.query)
        or not format_parse_within_budget(request.query)
        # An unreadable residual still allows subject verification.
        or _read_value(text.files).residual is None
    ):
        return None
    # A separate subject clause remains a search even if absent from the
    # catalog. For a file request, consider the residual and any topic the
    # planner could extract literally from it.
    subjects, _ = extract.fallback_clauses(request)
    filters = _read_value(text.filters)
    first = filters[0].text if filters else ""
    if not subjects or (
        first in subjects and file_request_residual(first) is None
    ):
        return None
    candidate = browse_plan(request, filters)
    if candidate.plan.formats == candidate.plan.extensions == "keep":
        return None
    residual = " ".join(subjects).casefold()
    topic = (
        file_request_residual(topic) or file_request_words(topic)
    ).casefold()
    if topic and topic != residual and topic in residual:
        # The planner separated a subject from the request wrapper.
        return None
    return candidate, (residual, *map(str.casefold, subjects))


def matches_catalog_subject(phrases, bundle, withdrawn, *, partial):
    # One whole Latin word of at least four characters, or two adjacent Han
    # characters, is enough to keep relevance. Check short phrases whole.
    terms = set(phrases)
    if partial:
        for phrase in phrases:
            terms.update(re.findall(r"[a-z0-9]{4,}", phrase))
            for run in re.findall(r"[\u3400-\u9fff]+", phrase):
                terms.update(run[i : i + 2] for i in range(len(run) - 1))
    pattern = re.compile(
        r"(?<![a-z0-9])(?:"
        + "|".join(map(re.escape, sorted(terms)))
        + r")(?![a-z0-9])"
    )
    return any(
        pattern.search(unicodedata.normalize("NFKC", name).casefold())
        for row in bundle.documents
        if row["dataset_id"] not in withdrawn
        for name in (row["title"], row["name"], *row["tags"])
    )


def date_and_format_search(
    request, plan, calendar, text: extract.TextEvidence
):
    if request.state.has_search or request.pending:
        return None
    original = request.model_copy(update={"query": text.original_query})
    area = place_check.initial_browse_area(original)
    named_year = time_check.first_turn_named_year(
        plan, request, text, calendar
    )
    residual, open_subject = _OPEN_SUBJECT.subn(" ", calendar.query)
    if named_year:
        residual = without_named_year_coverage(residual)
    residual = place_check.ranking_subject(residual, area)
    if extract.coverage_subject(residual, browse=True, numeric=bool(area)):
        return None
    stated = required_format_edit(request.query) or stated_format_edit(
        request.query, include_standard=True
    )
    time_patch = time_check.date_and_format_patch(text, calendar, named_year)
    if not (
        open_subject
        or time_patch["time"]
        or (area or stated)
        and not text.has_raw_time
        or omitted_file_formats(request.query)
        or stated_format_exclusions(request.query)
    ):
        return None
    exclude = (
        plan.formats.exclude
        if isinstance(plan.formats, FormatEdit)
        else "keep"
    )
    decisions = plan.decisions
    if decisions:
        # The literals supersede these decisions. Preserve the independently
        # grounded extension edit for the normal grounding check.
        decisions = decisions.model_copy(update={"subject": None})
    candidate = TurnPlan.model_validate(
        {
            **plan.model_dump(),
            "action": "new_search",
            "topic": None,
            "browse": True,
            "topic_zh": None,
            **(time_patch if plan.time_op == "keep" else {}),
            "formats": FormatEdit(
                include=IncludeEdit(**stated), exclude=exclude
            )
            if stated and plan.formats == "keep"
            else plan.formats,
            "decisions": decisions,
            "reason": "none",
            "clarification": None,
        }
    )
    if plan.formats != "keep":
        return candidate
    checked, _ = checked_formats(candidate, request, (request.query,))
    return checked


def recover_named_condition(
    plan, request, calendar, files, literal_clue_plan, update_date
):
    if (
        plan.action != "clarify"
        or isinstance(request, ChoiceTurn)
        or format_subjects(request.query)
    ):
        return plan
    if (
        plan.reason == "unsupported_condition"
        and not plan.clarification
        and _read_value(files.recoverable_format)
        and not request.pending
        and (topic := fallback_topic(request.query))
    ):
        return literal_clue_plan(request, calendar, topic)
    has_date = plan.clarification != "month" and (
        bool(calendar.english_range)
        or bool(
            not request.pending
            and date_operand(request.query, request.query)
            and not update_date(request.query)
        )
    )
    named_file = stated_format_edit(request.query) or omitted_file_formats(
        request.query
    )
    recover = {
        "ambiguous_time": has_date,
        "unsupported_condition": bool(has_date or named_file),
    }
    if (
        not recover.get(plan.reason)
        or plan.clarification
        and not has_date
        or unsupported_format_only(request.query)
    ):
        return plan
    topic = None if request.state.topic else request.query
    interval = date_operand(
        request.query, request.query
    ) or closed_replacement_period(request.query, calendar)
    written = stated_format_edit(request.query, include_standard=True)
    formats = (
        FormatEdit(include=IncludeEdit(**written), exclude="keep")
        if written
        else "keep"
    )
    return TurnPlan(
        action="new_search" if topic else "refine",
        topic=topic,
        time_op="set" if interval else "keep",
        time=interval,
        formats=formats,
        reason="none",
    )


def fallback_topic(query):
    """Keep the current search subject when a file question blocks planning."""
    if file_request_residual(query) is None:
        return ""
    return extract.join_fallback_topic(
        (
            clause
            if format_subjects(clause)
            else file_request_residual(clause) or clause
        )
        for clause in extract.query_clauses(query)
        if not (
            only_file_format(clause)
            or unsupported_format_only(clause)
            or extract.condition_clause(clause)
            or unnamed_file_negation(clause)
            or re.match(r"^(?:[時时]間|期間|time\b|coverage\b)", clause, re.I)
            and stated_civil_periods(clause)
        )
        and file_request_words(clause)
        and cues.searchable_clue(clause)
        and not cues.asks_file_contents(clause)
    )


def condition_only_plan(plan, request):
    return format_members.condition_only_plan(
        plan, request, fallback_topic, _OPEN_SUBJECT.search
    )


def topic_without_file_requirement(request, plan):
    if format_subjects(request.query) or format_subjects(plan.topic or ""):
        return None
    if plan.topic == request.query:
        return fallback_topic(request.query)
    if (
        plan.topic
        and not request.state.has_search
        and required_format_edit(request.query)
    ):
        return without_file_description(plan.topic)
    return None


def format_sources(
    original: TurnRequest, planning_request, answered, calendar
):
    """Reuse the original wording when a server time question was answered."""
    query = original.query
    if clauses := extract.coverage_file_clauses(calendar):
        query = ", ".join(clauses)
    if original.pending and (
        answered or planning_request.pending != original.pending
    ):
        return query, original.pending
    if original.pending and only_file_format(original.pending):
        return query, original.pending
    return (query,)


def keep_decided_files(original, legacy):
    return legacy.model_copy(
        update={
            field: getattr(original, field)
            for field in ("formats", "extensions")
            if getattr(original, field) != "keep"
        }
    )


def replacement_patch(current, replacement):
    if replacement == current:
        return "keep"
    if replacement is None:
        return "clear"
    return {
        "include": {"mode": replacement.mode, "values": replacement.include}
        if replacement.include
        else "clear",
        "exclude": replacement.exclude or "clear",
    }


def relaxed_files(plan, previous):
    # Compare the proposed executable groups with the committed predicates.
    base = previous if plan.action == "refine" else SearchState()
    fields = {"formats": FormatCondition, "extensions": ExtensionCondition}
    try:
        relaxed = all(
            _file_filter_relaxes(
                getattr(previous, name),
                apply_format_edit(
                    getattr(base, name), getattr(plan, name), kind
                ),
            )
            for name, kind in fields.items()
        )
    except FormatConflict:
        return plan  # The normal atomic commit reports the conflict.
    if relaxed:
        return plan
    patch = {
        name: replacement_patch(getattr(base, name), getattr(previous, name))
        for name in fields
    }
    return TurnPlan.model_validate({**plan.model_dump(), **patch})


def _file_filter_relaxes(before, after):
    if after is None:
        return True
    if before is None or not set(after.exclude) <= set(before.exclude):
        return False
    if not after.include:
        return True
    if not before.include:
        return False
    old, new = set(before.include), set(after.include)
    if before.mode == "all":
        return new <= old if after.mode == "all" else not old.isdisjoint(new)
    return old <= new if after.mode == "any" else len(old) == 1 and new <= old


def checked_formats(plan, request, sources):
    decision = getattr(plan.decisions, "format", None)
    if (
        plan.formats == "clear"
        or getattr(decision, "operation", None) in {"clear", "relax"}
    ) and (
        not stated_formats(sources[0])
        and widening_format_members(sources[0]) is not None
    ):
        return plan.model_copy(update={"formats": "clear"}), []
    ordered = format_members.ordered_file_plan(
        plan,
        request,
        sources,
        "formats",
        _apply_file_clauses,
        replacement_patch,
    )
    if ordered is not None:
        return ordered, []
    return format_members.check_formats(plan, request, sources)


def check_extensions(plan, request, sources):
    if checked := _check_planned_extensions(plan, request, sources):
        if checked.invalid_values and not any(map(names_extension, sources)):
            return ExtensionCheck(checked.plan)
        return checked
    values = (*sources, request.pending or "")
    if ungrounded_extensions(plan, request.state, values):
        plan = discard_mistaken_format_extensions(plan, values)
    wrong = ungrounded_extensions(plan, request.state, values)
    if literals := _recover_extensions(plan, request, sources, values, wrong):
        return literals
    if wrong:
        cleared = plan.model_copy(update={"extensions": "keep"})
        return ExtensionCheck(
            cleared, unconfirmed=any(map(names_extension, values))
        )
    return _fallback_extensions(plan, request, sources)


def _fallback_extensions(plan, request, sources):
    state = request.state
    operand = request_extension_operand(sources[0], with_topic=True)
    guarded = checked_file_groups(plan, state, sources, "extensions")
    if operand and guarded.extensions == "keep":
        suffixes, excluded = operand
        if excluded:
            before = getattr(state.extensions, "exclude", ())
            return browse_extensions(guarded, [], [*before, *suffixes])
        if not (state.has_search or request.pending):
            return browse_extensions(guarded, suffixes, [])
    edit, missed = format_members.rescued(
        guarded.extensions,
        request.state.extensions,
        sources[0],
        plan.topic,
        suffix=True,
    )
    return ExtensionCheck(
        guarded.model_copy(update={"extensions": edit}),
        invalid_values=tuple(missed),
    )


def _recover_extensions(plan, request, sources, values, wrong):
    if group_commands(sources, "extensions"):
        return None
    base = plan.model_copy(update={"extensions": "keep"}) if wrong else plan
    literals = literal_extension_edits(
        base, request.state, extract.file_edit_clauses(sources[0])
    )
    if literals is None:
        return None
    literal_edit, _ = format_members.grounded_members(
        literals.plan.extensions,
        request,
        sources,
        None,
        "extensions",
        plan.topic,
    )
    edit, missed = format_members.rescued(
        literal_edit,
        request.state.extensions,
        sources[0],
        plan.topic,
        suffix=True,
    )
    return ExtensionCheck(
        literals.plan.model_copy(update={"extensions": edit}),
        invalid_values=tuple(missed),
        unconfirmed=wrong and any(map(names_extension, values)),
        omitted_clauses=literals.omitted_clauses,
    )


def _check_planned_extensions(plan, request, sources):
    ordered = format_members.ordered_file_plan(
        plan,
        request,
        sources,
        "extensions",
        _apply_file_clauses,
        replacement_patch,
    )
    if ordered is not None:
        return ExtensionCheck(ordered)
    if isinstance(plan.extensions, str):
        return None
    state = request.state
    checked = checked_file_groups(plan, state, sources, "extensions")
    plan = (
        discard_mistaken_format_extensions(checked, sources)
        if not isinstance(checked.extensions, str)
        else checked
    )
    grounded, blocked = format_members.grounded_members(
        plan.extensions, request, sources, None, "extensions", plan.topic
    )
    query = sources[0]
    clauses = tuple(extract.file_edit_clauses(query))
    literal = literal_extension_edits(
        plan.model_copy(update={"extensions": grounded}), state, clauses
    )
    if literal and any(
        suffix_operation(clause)[0] in {"remove", "withdraw"}
        for clause in clauses
    ):
        return literal
    protected = format_members.written_groups(grounded)
    merged = grounded
    if literal:
        merged = format_members.fill_file_groups(
            grounded, literal.plan.extensions, ExtensionEdit
        )
    merged = format_members.require_suffix_mode(merged, literal)
    withheld = {value.rsplit(".", 1)[-1] for value in blocked}
    merged = format_members.without_members(merged, state.extensions, withheld)
    merged, missed = format_members.rescued(
        merged,
        state.extensions,
        query,
        plan.topic,
        blocked,
        suffix=True,
        protected=protected,
    )
    return ExtensionCheck(
        plan.model_copy(update={"extensions": merged}),
        omitted_clauses=tuple(literal.omitted_clauses if literal else ()),
        invalid_values=tuple(missed),
    )


def extension_notices(checked):
    if checked.omitted_clauses:
        return [condition_notices.other_clause_notice(checked.omitted_clauses)]
    if checked.unconfirmed:
        return unconfirmed_extension_notices()
    if checked.invalid_values:
        labels = [
            f"副檔名 {value}"
            if value.startswith(".")
            else value
            if value.startswith(("排除 ", "撤回"))
            else f"副檔名 .{value}"
            for value in checked.invalid_values
        ]
        return [condition_notices.omitted_notice(labels)]
    return []


def unconfirmed_extension_notices():
    return [
        condition_notices.omitted_notice(
            [condition_notices.UNCONFIRMED_EXTENSION]
        )
    ]


def closed_mixed_edit(text, confirmed):
    edit = _read_value(text.mixed_file_edit)
    unreadable = isinstance(edit, extract.UnreadableClause)
    if unreadable:
        raise ValueError("unreadable mixed file clause")
    if edit and (confirmed or not mixed_suffix_needs_planner(edit[1])):
        return edit
    return None


def explicit_file_refinement(query, state):
    if replacement := format_replacement(
        query, allow_other_clauses=only_file_format(query)
    ):
        return replacement
    if (
        format_addition(query, state.formats)
        or format_removal(query, state.formats)
        or not _affirmative_format_text(query).strip(" ,;.!?。")
        and any(edit["replace"] for edit in exclusion_clauses(query))
    ):
        return literal_format_patch(query, state)
    return None


def mixed_suffix_needs_planner(clauses):
    return any(
        names_extension(clause)
        and not (
            suffix_operation(clause)[2]
            or group_commands((clause,), "extensions")
        )
        for clause in clauses
    )


def closed_suffix_edit(query):
    clauses = tuple(filter(None, extract.file_edit_clauses(query)))
    return bool(clauses) and all(
        suffix_operation(c, checked=False)[2] for c in clauses
    )


def _suffix_patch(operation, mode, operand, current):
    values, negated = operand
    values = [value.removeprefix(".") for value in values]
    excluded = current.exclude if current else []
    if operation == "withdraw":
        remaining = [value for value in excluded if value not in values]
        return {"exclude": remaining or "clear"}
    if operation == "remove":
        return _suffix_withdrawal(current, values, mode)
    if negated or operation == "replace":
        if operation != "replace":
            values = [*excluded, *values]
        return {"exclude": list(dict.fromkeys(values))}
    if operation == "add" and current and current.include:
        values = [*current.include, *values]
        mode = current.mode
    return {"include": {"mode": mode, "values": list(dict.fromkeys(values))}}


def _suffix_withdrawal(current, values, mode):
    remaining = [
        value
        for value in getattr(current, "include", ())
        if value not in values
    ]
    include = {"mode": current.mode if current else mode, "values": remaining}
    return {"include": include if remaining else "clear"}


def _literal_suffix_patch(clause, state):
    operation, mode, operand = suffix_operation(clause)
    commands = group_commands((clause,), "extensions")
    patch = (
        _suffix_patch(operation, mode, operand, state.extensions)
        if operand
        else {}
    )
    return (
        ExtensionEdit(
            **{"include": "keep", "exclude": "keep", **commands, **patch}
        )
        if commands or patch
        else None
    )


@dataclass(frozen=True)
class ExtensionCheck:
    plan: TurnPlan
    unconfirmed: bool = False
    invalid_values: tuple[str, ...] = ()
    omitted_clauses: tuple[str, ...] = ()


def _file_clause_patch(clause, state, field):
    clause = re.sub(r"^(?:另外|另請|另请)\s*", "", clause)
    if field == "extensions":
        return _literal_suffix_patch(clause, state)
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


def _apply_file_clauses(query, base, field, kind):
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
    if not format_parse_within_budget(query) or cross_field_alternatives(
        query
    ):
        return proposed, []
    kind = FormatCondition if field == "formats" else ExtensionCondition
    recovered, missed = _apply_file_clauses(query, base, field, kind)
    if getattr(plan, field) == "keep":
        return recovered, missed
    if recovered == getattr(base, field):
        model = FormatEdit if field == "formats" else ExtensionEdit
        guarded = checked_file_groups(plan, base, (query,), field)
        edit = getattr(guarded, field)
        if isinstance(edit, model):
            actual = apply_format_edit(recovered, edit, kind)
            return actual, [
                *missed,
                *_early_file_changes(
                    getattr(base, field), proposed, actual, field
                ),
            ]
        return recovered, [
            *missed,
            *_early_file_changes(
                getattr(base, field), proposed, recovered, field
            ),
        ]
    return proposed, missed


def _early_file_changes(before, proposed, actual, field):
    noun = "格式" if field == "formats" else "副檔名"
    return [
        f"撤回{action}{noun} {' / '.join(sorted(missing))}"
        for group, action in (("include", "納入"), ("exclude", "排除"))
        if (
            missing := (
                set(getattr(before, group, ()))
                & set(getattr(actual, group, ()))
            )
            - set(getattr(proposed, group, ()))
        )
    ]


def _planned_suffix_values(edit):
    excluded = edit.exclude if isinstance(edit.exclude, list) else ()
    included = edit.include
    return set(excluded) | (
        set(included.values)
        if isinstance(included, ExtensionInclude)
        else set()
    )


def _missing_suffix_operand(operation, clause):
    return [clause] if operation != "set" and names_extension(clause) else []


def literal_extension_edits(plan, state, clauses):
    current = state.extensions if plan.action == "refine" else None
    keep = {"include": "keep", "exclude": "keep"}
    edits, omitted = {}, []
    for clause in clauses:
        operation, mode, operand = suffix_operation(clause)
        if not operand:
            omitted.extend(_missing_suffix_operand(operation, clause))
            continue
        if (
            operation == "set"
            and mode == "any"
            and not operand[1]
            and isinstance(plan.extensions, ExtensionEdit)
            and _planned_suffix_values(plan.extensions).intersection(
                value.removeprefix(".") for value in operand[0]
            )
        ):
            continue
        patch = _suffix_patch(operation, mode, operand, current)
        try:
            current = apply_format_edit(
                current, ExtensionEdit(**{**keep, **patch}), ExtensionCondition
            )
        except (FormatConflict, ValidationError):
            omitted.append(clause)
        else:
            edits.update(patch)
    if not (edits or omitted):
        return None
    if edits and not omitted and isinstance(plan.extensions, ExtensionEdit):
        keep = plan.extensions.model_dump()
    plan = plan.model_copy(
        update={
            "extensions": canonical_format_edit(
                ExtensionEdit(**{**keep, **edits})
            )
        }
    )
    return ExtensionCheck(plan, omitted_clauses=tuple(omitted))


def edit_coverage_files(plan, state, clauses):
    suffixes, formats, omitted = [], [], []
    for clause in clauses:
        if names_extension(clause) or group_commands((clause,), "extensions"):
            suffixes.append(clause)
        elif file_format_filter(clause) or literal_format_patch(clause, state):
            formats.append(clause)
        elif not unnamed_file_negation(clause):
            omitted.append(clause)
    if suffixes:
        request = TurnRequest(query=", ".join(suffixes), state=state)
        checked = check_extensions(plan, request, (request.query,))
        plan = checked.plan
        omitted.extend(
            f"副檔名 {clause}"
            for clause in suffixes
            if not (
                suffix_operation(clause)[2]
                or group_commands((clause,), "extensions")
                or clause in checked.omitted_clauses
            )
        )
        omitted = list(dict.fromkeys([*omitted, *checked.omitted_clauses]))
    notices = []
    if formats:
        plan, notices = browse_formats(", ".join(formats), state, plan)
    if omitted:
        notices.append(condition_notices.other_clause_notice(omitted))
    return plan, notices


def coverage_extensions(plan, request, calendar):
    if request.pending or plan.extensions != "keep":
        return ExtensionCheck(plan)
    if not request.state.has_search:
        correction = calendar.range_correction
        if (
            correction
            and (
                operand := request_extension_operand(
                    correction.after, with_topic=True
                )
            )
            and operand[1]
        ):
            return browse_extensions(plan, [], operand[0])
        return ExtensionCheck(plan)
    includes, excludes = [], []
    for clause in extract.coverage_file_clauses(calendar) or ():
        if operand := extension_filter_operand(clause):
            values, negated = operand
            (excludes if negated else includes).extend(values)
    if excludes and request.state.extensions:
        excludes = [*request.state.extensions.exclude, *excludes]
    return browse_extensions(plan, includes, excludes)


def browse_extensions(
    plan,
    includes,
    excludes,
    *,
    mode: Literal["any", "all"] = "any",
    previous=None,
):
    if not (includes or excludes):
        return ExtensionCheck(plan)
    try:
        edit = ExtensionEdit(
            include=ExtensionInclude(
                mode=mode, values=list(dict.fromkeys(includes))
            )
            if includes
            else "keep",
            exclude=list(dict.fromkeys(excludes)) if excludes else "keep",
        )
        apply_format_edit(previous, edit, ExtensionCondition)
    except (FormatConflict, ValidationError):
        return ExtensionCheck(plan, invalid_values=(*includes, *excludes))
    return ExtensionCheck(plan.model_copy(update={"extensions": edit}))


def reconcile_formats(query, plan, formats):
    """Name unsupported formats without applying or relabeling an edit."""
    omitted = omitted_file_formats(query)
    written, excluded = stated_format_operands(query)
    if (
        plan.formats != "keep"
        or not written
        or excluded
        and cross_field_alternatives(query)
    ):
        return formats, omitted
    negative, withdrawn = file_polarities(query, "formats")
    present = set(stated_formats(plan.topic or "")) | negative | withdrawn
    if formats:
        present.update(formats.include)
        present.update(formats.exclude)
    return formats, [*omitted, *sorted(set(written["values"]) - present)]

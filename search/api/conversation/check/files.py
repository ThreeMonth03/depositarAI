"""Check proposed formats and extensions against Read and prior state."""

import re
import unicodedata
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
    remove_excluded_inclusion,
)
from ..file_grounding import (
    affirmative_format_text,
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
    format_evidence,
    format_parse_within_budget,
    format_removal,
    format_replacement,
    group_commands,
    literal_format_patch,
    names_extension,
    names_recoverable_file_format,
    narrow_adjacent_format_inclusion,
    omitted_file_formats,
    only_file_format,
    request_extension_operand,
    required_format_edit,
    stated_format_conditions,
    stated_format_edit,
    stated_format_exclusions,
    stated_format_mode,
    stated_format_operands,
    stated_formats,
    ungrounded_extensions,
    ungrounded_formats,
    unsupported_format_only,
    without_file_description,
)
from ..planner_models import TurnPlan
from ..time import time_only, without_named_year_coverage
from ..wire_types import SearchState, TurnRequest
from . import format_members
from . import place as place_check
from . import time as time_check
from . import topic as topic_check
from .file_polarity import (
    file_polarities,
    file_polarity_misses,
    format_subjects,
    grounded_format_members,
)
from .format_members import ground_early_files as ground_early_files
from .suffix_edits import (
    ExtensionCheck,
    complete_suffix_members,
    literal_extension_edits,
    suffix_operation,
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
        if written := stated_format_edit(clause, include_standard=True):
            edit = FormatEdit(include=IncludeEdit(**written), exclude="keep")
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
        or topic_check.independent_search(request.query)
        or format_subjects(request.query)
    ):
        return plan
    if (
        plan.reason == "unsupported_condition"
        and not plan.clarification
        and _read_value(files.recoverable_format)
        and not request.pending
    ):
        if topic := fallback_topic(request.query):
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
        file_request_residual(clause) or clause
        for clause in extract.query_clauses(query)
        if not (
            only_file_format(clause)
            or unsupported_format_only(clause)
            or extract.condition_clause(clause)
            or re.match(r"^(?:[時时]間|期間|time\b|coverage\b)", clause, re.I)
            and stated_civil_periods(clause)
        )
        and file_request_words(clause)
        and cues.searchable_clue(clause)
        and not cues.asks_file_contents(clause)
    )


def condition_only_plan(plan, request):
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
        and not _OPEN_SUBJECT.search(request.query)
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


def topic_without_file_requirement(request, plan):
    if plan.formats == "keep" and format_subjects(request.query):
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


def _file_quote(plan):
    decision = getattr(plan.decisions, "format", None)
    if decision and decision.operation == "set":
        return decision.text
    return None


def checked_formats(plan, request, sources):
    query = sources[0]
    ordered = _ordered_file_plan(plan, request, sources, "formats")
    if ordered is not None:
        return ordered, []
    if plan.formats == "clear" and not group_commands(sources, "formats"):
        plan = plan.model_copy(update={"formats": "keep"})
    state = request.state.formats
    edit, blocked = format_members.contradicted(
        plan.formats, state, query, plan.topic
    )
    plan = plan.model_copy(update={"formats": edit})
    guarded = checked_file_groups(plan, request.state, sources, "formats")
    if getattr(edit, "include", None) == "clear" and state and state.include:
        if set(state.include) <= file_polarities(query, "formats")[1]:
            edit = FormatEdit(include="clear", exclude="keep")
            guarded = guarded.model_copy(
                update={
                    "formats": format_members.fill_file_groups(
                        edit, guarded.formats, FormatEdit
                    )
                }
            )
        elif getattr(guarded.formats, "include", None) != "clear":
            blocked.append(f"撤回納入格式 {' / '.join(state.include)}")
    checked = _ground_format_groups(guarded, request, sources)
    if checked is None:
        cleared = plan.model_copy(update={"formats": "keep"})
        quote = _file_quote(plan)
        _, superseded = format_evidence(query)
        if not quote or superseded.intersection(stated_formats(quote)):
            recovered, missed = _recover_formats(
                cleared, request, sources, blocked
            )
            return recovered, [*blocked, *missed]
        values = sorted(
            stated_formats(query) - stated_formats(plan.topic or "")
        )
        return cleared, values or [condition_notices.UNAPPLIED_FORMAT]
    if stated_format_mode(checked, sources).formats != checked.formats:
        return plan.model_copy(update={"formats": "keep"}), [
            condition_notices.UNAPPLIED_FORMAT
        ]
    recovered, missed = _recover_formats(checked, request, sources, blocked)
    return recovered, [*blocked, *missed]


def _ordered_file_plan(plan, request, sources, field):
    commands = group_commands(sources, field)
    if not commands:
        return None
    checker = (
        ungrounded_formats if field == "formats" else ungrounded_extensions
    )
    if (
        not isinstance(getattr(plan, field), str)
        and "keep" not in commands.values()
        and (len(commands) > 1 or not checker(plan, request.state, sources))
    ):
        return None
    if file_polarity_misses(getattr(plan, field), sources[0], field):
        return None
    base = request.state
    kind = FormatCondition if field == "formats" else ExtensionCondition
    result, missed = format_members.apply_file_clauses(
        sources[0], base, field, kind
    )
    if not missed and result != getattr(base, field):
        model = FormatEdit if field == "formats" else ExtensionEdit
        operand = replacement_patch(getattr(base, field), result)
        if isinstance(operand, dict):
            operand = model.model_validate(operand)
        return plan.model_copy(update={field: operand})
    return checked_file_groups(plan, base, sources, field)


def _ground_format_groups(plan, request, sources):
    if plan.formats == "keep":
        return plan
    decision = getattr(plan.decisions, "format", None)
    subject = getattr(plan.decisions, "subject", None)
    if (
        decision
        and subject
        and decision.operation == "clear"
        and decision.text in subject.text
        and stated_formats(subject.text)
    ):
        return plan.model_copy(update={"formats": "keep"})
    query = sources[0]
    current = getattr(getattr(plan.formats, "include", None), "values", ())
    if plan.topic and current and not _file_quote(plan):
        rest = re.sub(re.escape(plan.topic), " ", query, count=1, flags=re.I)
        if set(current) <= stated_formats(plan.topic) - stated_formats(rest):
            return plan.model_copy(update={"formats": "keep"})
    edit = plan.formats
    if isinstance(edit, str):
        return plan
    if narrowed := narrow_adjacent_format_inclusion(
        plan, request.state, sources
    ):
        return narrowed
    return (
        plan
        if grounded_format_members(edit, request, sources, _file_quote(plan))
        else None
    )


def _recover_formats(plan, request, sources, skip=()):
    query, state, edit = sources[0], request.state.formats, plan.formats
    misses = []
    partial = not isinstance(edit, FormatEdit) or "keep" in (
        edit.include,
        edit.exclude,
    )
    if partial and not (skip and edit == "keep"):
        literal = _literal_format_fallback(
            plan.model_copy(update={"formats": "keep"}), request, sources
        )
        if literal is None:
            return plan, [condition_notices.UNAPPLIED_FORMAT]
        filled, _ = format_members.contradicted(
            literal.formats, state, query, plan.topic
        )
        filled = format_members.without_members(
            filled, state, format_members.named_misses(skip)
        )
        edit = format_members.fill_file_groups(edit, filled, FormatEdit)
        edit = _without_excluded_inclusion(edit, state)
    edit, named = format_members.rescued(
        edit, state, query, plan.topic, {*skip, *misses}
    )
    return plan.model_copy(update={"formats": edit}), [*misses, *named]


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
    if plan.topic == query and file_request_residual(query) is not None:
        written = stated_format_edit(query, include_standard=True)
    else:
        if plan.topic and stated_formats(plan.topic):
            query = re.sub(
                re.escape(plan.topic), " ", query, count=1, flags=re.I
            )
        written = _literal_inclusion(query, request)
    if not written and len(sources) > 1 and only_file_format(sources[1]):
        written = stated_format_edit(sources[1], include_standard=True)
    if written:
        reading = format_members.turn_reading(sources[0], plan.topic)
        written["values"] = sorted(
            set(written["values"])
            - format_subjects(sources[0])
            - reading[2]
            - reading[3]
        )
        if not written["values"]:
            written = None
    if written:
        edit = FormatEdit(include=IncludeEdit(**written), exclude="keep")
        plan = plan.model_copy(update={"formats": edit})
    edited = checked_file_groups(plan, request.state, sources, "formats")
    if checked := checked_format_edit(edited, request.state, sources):
        return stated_format_mode(checked, sources)
    return None


def _literal_inclusion(query, request):
    written = required_format_edit(query)
    if not written and (
        omitted_file_formats(query)
        or names_recoverable_file_format(query)
        or stated_format_conditions(query)
        or not request.state.has_search
        and file_request_residual(query) is not None
    ):
        written, _ = stated_format_operands(query)
    if not written and not request.state.has_search:
        written = next(
            (
                operand
                for clause in extract.query_clauses(query)
                if stated_format_conditions(clause) or only_file_format(clause)
                if (operand := stated_format_operands(clause)[0])
            ),
            None,
        ) or _required_format_operand(query, request.state)
    return written


def _required_format_operand(query, state):
    for clause in extract.query_clauses(query):
        if not (only_file_format(clause) or extract.condition_clause(clause)):
            continue
        try:
            edit = literal_format_patch(clause, state)
        except FormatConflict:
            return None
        if isinstance(edit, FormatEdit) and isinstance(
            edit.include, IncludeEdit
        ):
            return edit.include.model_dump()
    return None


def check_extensions(plan, request, sources):
    if checked := _check_planned_extensions(plan, request, sources):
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
    if (
        not (request.state.has_search or request.pending)
        and plan.extensions == "keep"
        and (operand := request_extension_operand(sources[0], with_topic=True))
    ):
        suffixes, excluded = operand
        return browse_extensions(
            plan, [] if excluded else suffixes, suffixes if excluded else []
        )
    return ExtensionCheck(
        checked_file_groups(plan, request.state, sources, "extensions")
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
    return ExtensionCheck(
        literals.plan,
        unconfirmed=wrong and any(map(names_extension, values)),
        omitted_clauses=literals.omitted_clauses,
    )


def _check_planned_extensions(plan, request, sources):
    if (
        ordered := _ordered_file_plan(plan, request, sources, "extensions")
    ) is not None:
        return ExtensionCheck(ordered)
    if plan.extensions != "keep":
        if missed := file_polarity_misses(
            plan.extensions, sources[0], "extensions"
        ):
            return ExtensionCheck(
                plan.model_copy(update={"extensions": "keep"}),
                invalid_values=tuple(missed),
            )
        guarded = checked_file_groups(
            plan, request.state, sources, "extensions"
        )
        if guarded.extensions != "keep" and not ungrounded_extensions(
            guarded, request.state, sources
        ):
            return _complete_suffix_groups(guarded, request, sources[0])
    return None


def _complete_suffix_groups(guarded, request, query):
    literal = literal_extension_edits(
        guarded, request.state, extract.file_edit_clauses(query)
    )
    merged = guarded.extensions
    if literal is not None:
        merged = format_members.fill_file_groups(
            merged, literal.plan.extensions, ExtensionEdit
        )
    merged, missed = complete_suffix_members(merged, query)
    return ExtensionCheck(
        guarded.model_copy(update={"extensions": merged}),
        invalid_values=missed,
        omitted_clauses=literal.omitted_clauses if literal else (),
    )


def explicit_file_refinement(query, state):
    if replacement := format_replacement(
        query, allow_other_clauses=only_file_format(query)
    ):
        return replacement
    if (
        format_addition(query, state.formats)
        or format_removal(query, state.formats)
        or not affirmative_format_text(query).strip(" ,;.!?。")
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


def edit_coverage_files(plan, state, clauses):
    suffixes, formats, omitted = [], [], []
    for clause in clauses:
        if names_extension(clause) or group_commands((clause,), "extensions"):
            suffixes.append(clause)
        elif file_format_filter(clause) or literal_format_patch(clause, state):
            formats.append(clause)
        else:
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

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
    keeps_condition,
)
from ..extract import read_planning_value as _read_value
from ..file_edits import (
    MAX_FORMAT_VALUES,
    ExtensionEdit,
    ExtensionInclude,
    FormatConflict,
    FormatEdit,
    IncludeEdit,
    apply_format_edit,
    canonical_format_edit,
)
from ..file_grounding import (
    _group_commands,
    checked_file_groups,
    checked_format_edit,
    cross_field_alternatives,
    discard_mistaken_format_extensions,
    extension_filter_operand,
    file_format_filter,
    file_request_residual,
    file_request_words,
    format_parse_within_budget,
    format_replacement,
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
from ..time import named_years
from ..wire_types import SearchState, TurnRequest
from . import evidence as decision_evidence
from . import place as place_check
from . import time as time_check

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


@dataclass(frozen=True)
class ExtensionCheck:
    plan: TurnPlan
    unconfirmed: bool = False
    invalid_values: tuple[str, ...] = ()
    omitted_clauses: tuple[str, ...] = ()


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
        (wording,) = named_years(request.query)
        residual = re.sub(
            rf"{re.escape(wording)}(?:['’]s\b)?", " ", residual, count=1
        )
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
        decisions = decisions.model_copy(
            update={"subject": None, "time": None, "format": None}
        )
    candidate = TurnPlan.model_validate(
        {
            **plan.model_dump(),
            "action": "new_search",
            "topic": None,
            "browse": True,
            "topic_zh": None,
            **time_patch,
            "formats": FormatEdit(
                include=IncludeEdit(**stated), exclude=exclude
            )
            if stated
            else plan.formats,
            "decisions": decisions,
            "reason": "none",
            "clarification": None,
        }
    )
    return (
        checked_format_edit(candidate, request.state, (request.query,))
        or candidate
    )


def recover_named_condition(
    plan, request, calendar, files, literal_clue_plan, update_date
):
    if plan.action != "clarify" or isinstance(request, ChoiceTurn):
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


def topic_without_file_requirement(request, plan):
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
    if not (original.decisions and original.decisions.format):
        return legacy
    return legacy.model_copy(
        update={
            name: getattr(original, name)
            for name in decision_evidence.DECISION_OPERANDS["format"]
        }
    )


def decision_format(plan, request):
    decision = plan.decisions.format
    if keeps_condition(plan, decision) and plan.action == "refine":
        edit = "keep"
    elif keeps_condition(plan, decision):
        edit = replacement_patch(None, request.state.formats)
    else:
        edit = "keep"
    return TurnPlan.model_validate({**plan.model_dump(), "formats": edit})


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
    written = required_format_edit(sources[0]) if not request.pending else None
    decision = plan.decisions.format if plan.decisions else None
    if written and (
        not request.state.has_search or plan.action == "new_search"
    ):
        edit = FormatEdit(include=IncludeEdit(**written), exclude="keep")
        plan = plan.model_copy(update={"formats": edit})
    elif decision and decision.operation in {"keep", "clear"}:
        if (
            decision.operation == "clear"
            and "do not require" in sources[0].lower()
        ):
            return plan.model_copy(update={"formats": "clear"}), False
        plan = decision_format(plan, request)
    else:
        plan = _ground_named_formats(plan, request, sources)
    if ungrounded_formats(plan, request.state, sources):
        plan = plan.model_copy(update={"formats": "keep"})
        plan = checked_file_groups(plan, request.state, sources, "formats")
    edited = checked_file_groups(plan, request.state, sources, "formats")
    if checked := checked_format_edit(edited, request.state, sources):
        return stated_format_mode(checked, sources), False
    return plan.model_copy(update={"formats": "keep"}), True


def _ground_named_formats(plan, request, sources):
    wrong = ungrounded_formats(plan, request.state, sources)
    if wrong and not (request.state.has_search or request.pending):
        narrowed = narrow_adjacent_format_inclusion(
            plan, request.state, sources
        )
        if narrowed is not None:
            return narrowed
    omitted = omitted_file_formats(sources[0])
    written = stated_format_edit(
        sources[0],
        include_standard=bool(omitted)
        or (
            (plan.formats == "keep" or wrong)
            and file_request_residual(sources[0]) is not None
        ),
    )
    if not written:
        written = _required_format_operand(sources[0], request.state)
    if (
        not written
        and not stated_format_conditions(sources[0])
        and len(sources) > 1
        and only_file_format(sources[1])
    ):
        written = stated_format_edit(sources[1], include_standard=True)
    if (
        not written
        and not names_recoverable_file_format(sources[0])
        and not omitted
    ):
        return plan
    current = plan.formats
    if not written:
        return plan.model_copy(update={"formats": "keep"}) if wrong else plan
    include = current.include if isinstance(current, FormatEdit) else current
    if not wrong and isinstance(include, IncludeEdit):
        if set(include.values) == set(written["values"]):
            return plan
    exclude = (
        current.exclude
        if isinstance(current, FormatEdit) and not wrong
        else "keep"
    )
    edit = FormatEdit(include=IncludeEdit(**written), exclude=exclude)
    return plan.model_copy(update={"formats": edit})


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
    values = (*sources, request.pending or "")
    if ungrounded_extensions(plan, request.state, values):
        plan = discard_mistaken_format_extensions(plan, values)
    wrong = ungrounded_extensions(plan, request.state, values)
    if not _group_commands(sources, "extensions"):
        base = (
            plan.model_copy(update={"extensions": "keep"}) if wrong else plan
        )
        literals = literal_extension_edits(
            base, request.state, extract.file_edit_clauses(sources[0])
        )
        if literals is not None:
            return ExtensionCheck(
                literals.plan,
                unconfirmed=wrong and any(map(names_extension, values)),
                omitted_clauses=literals.omitted_clauses,
            )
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


_SUFFIX_ALL = re.compile(
    r"^(?:with\s+)?both\s+|^(?:同[時时]|必須|必须)(?:有|包含)?\s*|"
    r"\s*(?:都[要需](?:有)?|全部都要|are all required)$",
    re.I,
)
_SUFFIX_EDIT = re.compile(
    r"^(?:(?P<add>add\b|(?:再)?加[上入]|增列)"
    r"|(?P<replace>only exclude|只排除|排除(?:清單|清单)?改[成為为]"
    r"|replace (?:the )?(?:excluded|blocked) (?:extensions?|suffixes) with)"
    r"|(?P<withdraw>(?:withdraw|remove|undo|lift) (?:the )?exclusion"
    r"(?: of| on| for)?\b|(?:取消|解除|移除)\s*排除))\s*",
    re.I,
)


_SUFFIX_MEMBER = re.compile(
    r"把?\s*(?P<zh>\.[a-z0-9]+)\s*(?:從|从)(?:接受的|允許的|包含的)"
    r"副[檔档]名(?:中)?(?:移除|拿掉)"
    r"|(?:remove|drop)\s+(?P<en>\.[a-z0-9]+)\s+from\s+"
    r"(?:the\s+)?(?:accepted|allowed|included)\s+(?:suffixes|extensions)",
    re.I,
)
_SUFFIX_ADD_OPTION = re.compile(
    r"副[檔档]名(?:可|可以)?(?:再)?(?:加|加入)\s*(\.[a-z0-9]+)"
    r"(?:\s*作為選項)?",
    re.I,
)
_SUFFIX_NOUN = re.compile(
    r"\s+(?:file\s+)?(?:suffix|extension)$|(?:的)?副[檔档]名$", re.I
)


def _suffix_operation(clause, *, checked=True):
    clause = unicodedata.normalize("NFKC", clause).strip().rstrip(" .!?。")
    if checked and (member := _SUFFIX_MEMBER.fullmatch(clause)):
        return "remove", "any", ([member["zh"] or member["en"]], False)
    if checked and (addition := _SUFFIX_ADD_OPTION.fullmatch(clause)):
        return "add", "any", ([addition[1]], False)
    if match := _SUFFIX_EDIT.match(clause):
        payload = clause[match.end() :]
        if checked and match.lastgroup == "withdraw":
            payload = _SUFFIX_NOUN.sub("", payload)
            payload = re.sub(
                r"^(?:the\s+)?(?:files ending in\s+)?", "", payload, flags=re.I
            )
        return match.lastgroup, "any", extension_filter_operand(payload)
    stripped, count = _SUFFIX_ALL.subn("", clause)
    operand = extension_filter_operand(stripped)
    return "set", "all" if count else "any", operand


def closed_suffix_edit(query):
    clauses = tuple(filter(None, extract.file_edit_clauses(query)))
    return bool(clauses) and all(
        _suffix_operation(c, checked=False)[2] for c in clauses
    )


def _suffix_patch(operation, mode, operand, current):
    values, negated = operand
    values = [value.removeprefix(".") for value in values]
    excluded = current.exclude if current else []
    if operation == "withdraw":
        remaining = [value for value in excluded if value not in values]
        return {"exclude": remaining or "clear"}
    if operation == "remove":
        include = current.include if current else ()
        remaining = [value for value in include if value not in values]
        return {
            "include": {"mode": current.mode, "values": remaining}
            if remaining
            else "clear"
        }
    if negated or operation == "replace":
        if operation != "replace":
            values = [*excluded, *values]
        return {"exclude": list(dict.fromkeys(values))}
    if operation == "add" and current and current.include:
        values = [*current.include, *values]
        mode = current.mode
    return {"include": {"mode": mode, "values": list(dict.fromkeys(values))}}


def _literal_suffix_patch(clause, state):
    operation, mode, operand = _suffix_operation(clause)
    commands = _group_commands((clause,), "extensions")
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


def _file_proposal_matches(query, base, plan, proposed, field):
    if proposed is None:
        return False
    before = getattr(base, field)
    check = ungrounded_formats if field == "formats" else ungrounded_extensions
    if check(plan, base, (query,)):
        return False
    if proposed == before:
        return True
    if before is None:
        written = required_format_edit(query) if field == "formats" else None
        return not written or set(proposed.include) == set(written["values"])
    if field == "formats" and before.exclude == proposed.exclude:
        if written := stated_format_edit(query, include_standard=True):
            named = set(written["values"])
            if named == set(proposed.include) and not named & stated_formats(
                plan.topic or ""
            ):
                return (
                    len(proposed.include) == 1
                    or proposed.mode == written["mode"]
                )
    return (
        set(before.include) <= set(proposed.include)
        and set(before.exclude) <= set(proposed.exclude)
        and (before.mode == proposed.mode or len(before.include) < 2)
    )


def _file_change_labels(field, before, proposed, retained):
    """Name the proposed differences that were actually reverted."""
    name = "格式" if field == "formats" else "副檔名"
    labels = []
    for group, operation in (("include", "納入"), ("exclude", "排除")):
        initial = set(getattr(before, group, ()))
        written = set(getattr(proposed, group, ()))
        actual = set(getattr(retained, group, ()))
        if added := written - actual - initial:
            labels.append(f"{operation}{name} {' / '.join(sorted(added))}")
        if removed := (initial & actual) - written:
            labels.append(
                f"撤回{operation}{name} {' / '.join(sorted(removed))}"
            )
    if proposed and retained and proposed.mode != retained.mode:
        if len(proposed.include) > 1 or len(retained.include) > 1:
            labels.append(f"變更{name}模式為 {proposed.mode}")
    return labels


def _commit_file_clauses(query, field):
    for clause in extract.query_clauses(query):
        if field == "formats" or _suffix_operation(clause)[2]:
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
        if edit := _read_value(text.dated_replacement):
            try:
                return apply_format_edit(current, edit), missed
            except FormatConflict:
                missed.append(query)
    return getattr(state, field), missed


def commit_file_group(query, base, plan, proposed, field):
    """Build each list by applying the evidence in source order."""
    current = getattr(base, field)
    if field == "formats":
        if not format_parse_within_budget(query):
            return current, []
        try:
            literal_format_patch(query, base)
        except (FormatConflict, ValidationError):
            return current, [query]
    kind = FormatCondition if field == "formats" else ExtensionCondition
    if current is None and _file_proposal_matches(
        query, base, plan, proposed, field
    ):
        return proposed, []
    retained, missed = _apply_file_clauses(query, base, field, kind)
    if (
        retained == current
        and not missed
        and _file_proposal_matches(query, base, plan, proposed, field)
    ):
        return proposed, []
    differences = _file_change_labels(field, current, proposed, retained)
    if (
        not differences
        and proposed
        and retained
        and (
            set(proposed.include) == set(retained.include)
            and set(proposed.exclude) == set(retained.exclude)
        )
    ):
        retained = proposed
    return retained, missed + differences


def _planned_suffix_values(edit):
    excluded = edit.exclude if isinstance(edit.exclude, list) else ()
    included = edit.include
    return set(excluded) | (
        set(included.values)
        if isinstance(included, ExtensionInclude)
        else set()
    )


def literal_extension_edits(plan, state, clauses):
    current = state.extensions if plan.action == "refine" else None
    keep = {"include": "keep", "exclude": "keep"}
    edits, omitted = {}, []
    for clause in clauses:
        operation, mode, operand = _suffix_operation(clause)
        if not operand:
            if operation != "set" and names_extension(clause):
                omitted.append(clause)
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
        if names_extension(clause) or _group_commands((clause,), "extensions"):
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
                _suffix_operation(clause)[2]
                or _group_commands((clause,), "extensions")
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
    if request.pending:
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
    """Account for affirmative formats after the executable edits."""
    written, excluded = stated_format_operands(query)
    omitted = omitted_file_formats(query)
    if not written or excluded and cross_field_alternatives(query):
        return formats, omitted
    values = written["values"]
    missing = set(values).difference(
        formats.include if formats else (), stated_formats(plan.topic or "")
    )
    if not missing:
        return formats, omitted
    decision = getattr(plan.decisions, "format", None)
    if (
        plan.action == "new_search"
        and (decision is None or decision.operation in {"keep", "clear"})
        and not _group_commands((query,), "formats")
        and missing
        == set(values).difference(formats.include if formats else ())
    ):
        try:
            edit = FormatEdit(include=IncludeEdit(**written), exclude="keep")
            return apply_format_edit(formats, edit), omitted
        except FormatConflict:
            pass
    return formats, [*omitted, *sorted(missing)]


def commit_formats(query, latest, base, plan, proposed):
    """Commit format groups, with latest exclusions overriding inclusion."""
    formats, missed = commit_file_group(query, base, plan, proposed, "formats")
    formats, exclusions = _commit_format_exclusions(
        latest, base.formats, formats
    )
    return formats, [*missed, *exclusions]


def _commit_format_exclusions(query, before, formats):
    """Enforce the latest exclusions after independently applying edits."""
    requested = stated_format_exclusions(query)
    if not requested:
        return formats, []
    if cross_field_alternatives(query):
        return before, [f"排除 {name}" for name in requested]
    existing = getattr(formats, "exclude", ())
    exclude = list(dict.fromkeys([*existing, *requested]))
    if len(exclude) > MAX_FORMAT_VALUES:
        return formats, [
            f"排除 {name}" for name in requested if name not in existing
        ]
    mode = formats.mode if formats else "any"
    include = [
        name
        for name in getattr(formats, "include", ())
        if name not in requested
    ]
    result = FormatCondition.model_validate(
        {"mode": mode, "include": include, "exclude": exclude}
    )
    return result, []

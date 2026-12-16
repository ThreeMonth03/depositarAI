"""Validate and repair planner decisions using turn and catalog evidence."""

from .. import cues, places
from ..calendar import (
    compares_quantities,
    date_edit_text,
    date_operand,
    quantity_only_evidence,
    stated_years,
    without_titles,
)
from ..contract import grounded_format_inclusion
from ..decisions import (
    ConditionDecisions,
    PlaceAnchor,
    STATE_FIELD_IDS,
    check_decision,
)
from ..time import relative_literals


def ground_decisions(output, request, sources):
    """Strip ungrounded fields while retaining their legacy operands."""
    if (
        not isinstance(output, dict)
        or "decisions" not in output
        or output.get("action") not in ("new_search", "refine")
    ):
        return output, ()
    raw = ConditionDecisions.read(output["decisions"])
    independent = output["action"] == "new_search" or cues.switches_topic(
        sources[0], request.state.topic
    )
    subject = check_decision(
        raw.subject,
        "subject",
        sources,
        request.state,
        independent=independent,
    )
    checked = {**output}
    subject = _grounded_subject(checked, subject, request.state, independent)
    independent = independent or (
        subject is not None and subject.operation == "set"
    )
    fields = _ground_condition_fields(
        raw, request, sources, subject, independent
    )
    fields["subject"] = subject
    if not _valid_period(
        checked.get("period_selection"), fields["time"], request, sources
    ):
        checked.pop("period_selection", None)
        fields["time"] = None
    fields["place"] = _ground_place(fields["place"], request, sources[0])
    unsupported = _grounded_omissions(raw.unsupported, request, sources)
    missing = tuple(name for name in STATE_FIELD_IDS if fields[name] is None)
    if len(missing) == len(STATE_FIELD_IDS):
        checked.pop("decisions")
    else:
        checked["decisions"] = ConditionDecisions(
            **fields, unsupported=unsupported
        ).model_dump(exclude_none=True)
    return checked, missing


def _grounded_omissions(labels, request, sources):
    if not labels:
        return []
    year = explicit_coverage_year(request)
    omissions = []
    for label in labels:
        evidence = [query for query in sources if label in query]
        if not label.strip() or not evidence:
            continue
        if year and "".join(label.split()).removesuffix("年") == year.start:
            if not any(
                compares_quantities(query, evidence=label)
                for query in evidence
            ):
                continue
        if not all(
            quantity_only_evidence(query, label, incidental_only=True)
            for query in evidence
        ):
            omissions.append(label)
    return omissions


def _ground_place(place, request, query):
    if place is None:
        return None
    if place.reference == "record" and not record_place_evidence(
        place, request
    ):
        return None
    if place.operation == "clear" and places.relative_location(query):
        return None
    return place


def _ground_condition_fields(raw, request, sources, subject, independent):
    year = explicit_coverage_year(request)
    if year == request.state.time:
        year = None
    fields = {}
    for name in ("time", "format", "place"):
        decision = check_decision(
            getattr(raw, name),
            name,
            sources,
            request.state,
            independent=independent,
        )
        if _conflicting_keep(decision, name, subject, independent, year):
            decision = None
        fields[name] = decision
    return fields


def _conflicting_keep(decision, name, subject, independent, year):
    if decision is None or decision.operation != "keep":
        return False
    return (name == "time" and year is not None) or (
        independent and subject is not None and decision.text in subject.text
    )


def explicit_coverage_year(request):
    query = request.query
    outside_titles = without_titles(query)
    years = stated_years(outside_titles)
    if (
        request.pending
        or len(years) != 1
        or relative_literals(outside_titles)
        or cues.before_final_time_clear(query)
    ):
        return None
    ((match, _),) = years
    if not match["year"] and date_edit_text(outside_titles) != match[0]:
        return None
    year = date_operand(query, query)
    return year if year and year.precision == ("year", "year") else None


def _grounded_subject(output, decision, previous, independent):
    if decision is None:
        return None
    if decision.operation == "keep":
        return decision if not independent and previous.topic else None
    if decision.operation != "set":
        return None
    if not output.get("topic"):
        if not cues.searchable_clue(decision.text):
            return None
        # A verified subject quotation can supply a missing legacy operand.
        output["topic"] = decision.text
    return decision


def _valid_period(selection, decision, request, sources):
    if selection is None:
        return True
    if decision is None or decision.operation != "set":
        return False
    positions = {row.position for row in request.shown_periods}
    return any(selection["text"] in query for query in sources) and all(
        side["position"] in positions for side in selection["sides"]
    )


DECISION_OPERANDS = {
    "subject": ("topic", "topic_zh"),
    "time": (
        "time_op",
        "time",
        "lunar_time",
        "relative_time",
        "time_clear_text",
        "period_selection",
    ),
    "format": ("formats", "extensions"),
    "place": (),
}


def repair_decisions(first, retried, missing, query):
    if not isinstance(retried, dict) or retried.get("action") != first.get(
        "action"
    ):
        return first
    decisions = {**first.get("decisions", {})}
    repaired = {**first}
    for name in missing:
        if decision := retried.get("decisions", {}).get(name):
            decisions[name] = decision
            for operand in DECISION_OPERANDS[name]:
                repaired.pop(operand, None)
                if operand in retried:
                    repaired[operand] = retried[operand]
    if decisions:
        repaired["decisions"] = decisions
    _repair_format_inclusion(repaired, first, retried, query)
    return repaired


def _repair_format_inclusion(repaired, first, retried, query):
    decision = repaired.get("decisions", {}).get("format", {})
    if decision.get("operation") not in {"keep", "clear"}:
        return
    if grounded_format_inclusion(repaired.get("formats"), query):
        return
    for proposal in (first, retried):
        if include := grounded_format_inclusion(
            proposal.get("formats"), query
        ):
            repaired["formats"] = {
                "include": include.model_dump(),
                "exclude": "keep",
            }
            return


def record_place_evidence(decision, request):
    for place in request.shown_places:
        if place.position == decision.position:
            return PlaceAnchor(key=place.key, source="record")
    return None

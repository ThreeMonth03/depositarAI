"""Validate and repair planner decisions using turn and catalog evidence."""

from .. import cues, places
from ..calendar import date_operand
from ..calendar_masking import (
    catalog_date_clause,
    quantity_only_evidence,
    without_titles,
)
from ..civil_dates import compares_quantities, date_edit_text, stated_years
from ..decisions import (
    STATE_FIELD_IDS,
    ConditionDecisions,
    PlaceAnchor,
    check_decision,
)
from ..mention_read import condition_mentions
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
    if checked.get("browse"):
        missing = tuple(name for name in missing if name != "subject")
    if len(missing) == len(STATE_FIELD_IDS):
        checked.pop("decisions")
    else:
        checked["decisions"] = ConditionDecisions(
            **fields, unsupported=unsupported
        ).model_dump(exclude_none=True)
    if checked.get("mention_roles"):
        missing = _unslotted_decisions(missing, request)
    return checked, missing


def _unslotted_decisions(missing, request):
    """A slot already supplies the decision for its written operand."""
    fields = {
        mention.field
        for mention in condition_mentions(
            request.mention_query or request.query
        )
    }
    completed = {"time"} & fields
    if fields & {"formats", "extensions"}:
        completed.add("format")
    return tuple(field for field in missing if field not in completed)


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
    if place.reference == "record" and (
        place.operation not in {"set", "relax"}
        or not record_place_evidence(place, request)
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
    if catalog_date_clause(
        outside_titles[: match.start()], outside_titles[match.end() :]
    ):
        return None
    if not match["year"] and date_edit_text(outside_titles) != match[0]:
        return None
    year = date_operand(query, query)
    return year if year and year.precision == ("year", "year") else None


def _grounded_subject(output, decision, previous, independent):
    if decision is None or output.get("browse"):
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
        "negated_time",
        "time",
        "lunar_time",
        "relative_time",
        "time_clear_text",
        "period_selection",
    ),
    "format": ("formats", "extensions"),
    "place": (),
}


def repair_decisions(first, retried, missing):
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
    return repaired


def record_place_evidence(decision, request):
    for place in request.shown_places:
        if place.position == decision.position:
            return PlaceAnchor(key=place.key, source="record")
    return None

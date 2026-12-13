"""Bind relative selections to a public record and its verified period."""

from datetime import date
import re

from search.planning.conditions import classify_parts, supplemental_formats
from search.planning.predicates import combine, project

from ..retrieval.engine import executable_conditions, public_conditions
from ..retrieval.index import area_members, place_state
from ..retrieval.results import catalog_card
from ..retrieval.schemas import RetrievalResponse
from ..shared.catalog import withdrawals
from .calendar import series_title_period
from ..shared.dates import Interval
from .decisions import MAX_SHOWN_TITLE_CHARS, ShownPeriod


def _period(metadata):
    stated = metadata.get("temporal", {})
    start, end = stated.get("start"), stated.get("end")
    issue = series_title_period(
        metadata.get("title", ""), metadata.get("title_coverage")
    )
    if not start and not end and issue and metadata.get("title_coverage"):
        start = end = issue[2]
    if not (start and end):
        return None
    try:
        return Interval(start=start, end=end, role="record_period")
    except ValueError:
        return None


def shown_periods(identifiers, metadata):
    return [
        ShownPeriod(
            position=pos, title=title[:MAX_SHOWN_TITLE_CHARS], period=period
        )
        for pos, key in enumerate(identifiers, 1)
        if (row := metadata.get(key))
        and (title := row.get("title"))
        and (period := _period(row)) is not None
    ]


def _date_spellings(value):
    """Use verified endpoints to remove a date marker from a series title."""
    spellings = {value, value.replace("-", ""), value.replace("-", "/")}
    if len(value) == 10:
        day = date.fromisoformat(value)
        spellings.add(day.strftime("%Y%j"))
    return spellings


def _series_key(metadata, period):
    if not metadata["publisher"] or period.start != period.end:
        return None
    title = metadata["title"].casefold()
    issue = series_title_period(title, metadata.get("title_coverage"))
    if issue and issue[2] == period.start:
        return metadata["publisher"], issue[:2]
    matches = [
        part
        for part in _date_spellings(period.start)
        if len(part) > 4 and title.count(part) == 1
    ]
    if len(matches) != 1:
        return None
    prefix, suffix = title.split(matches[0])
    signature = re.sub(r"[^\w]+", "", prefix + suffix)
    if not signature or len(signature) < 4:
        return None
    return metadata["publisher"], prefix, suffix


def _neighbor(anchor, period, direction, metadata, excluded):
    family = _series_key(anchor, period)
    if family is None:
        return None
    low, high = period.compile()
    found = []
    for key, row in metadata.items():
        if key in excluded or row["publisher"] != anchor["publisher"]:
            continue
        other = _period(row)
        if other is None or period.precision != other.precision:
            continue
        first, last = other.compile()
        order = last if direction == -1 and last < low else None
        if direction == 1 and first > high:
            order = -first
        if order is not None and _series_key(row, other) == family:
            found.append((order, key, other))
    if not found:
        return None
    found.sort(reverse=True)
    if len(found) > 1 and found[0][0] == found[1][0]:
        return None
    _, key, selected = found[0]
    return key, selected


def _select(side, identifiers, metadata, excluded):
    if side.position > len(identifiers):
        return None
    key = identifiers[side.position - 1]
    if key in excluded or key not in metadata:
        return None
    row = metadata[key]
    if (period := _period(row)) is None:
        return None
    if not side.offset:
        return key, period
    return _neighbor(row, period, side.offset, metadata, excluded)


def resolve_periods(sides, identifiers, metadata, excluded):
    selected = [
        _select(side, identifiers, metadata, excluded) for side in sides
    ]
    if any(item is None for item in selected):
        return None
    if len({key for key, _ in selected}) != len(selected):
        return None
    return selected


def _condition_parts(key, row, conditions, area_ids):
    return classify_parts(
        project(row),
        conditions,
        declared=supplemental_formats(row),
        place_state=place_state(key, row, area_ids)
        if area_ids is not None
        else None,
    )


def selected_search(settings, bundle, identifiers, state, request_id, context):
    """Render only eligible catalog rows in the user-selected side order."""
    parsed = public_conditions(state.model_dump())
    conditions = executable_conditions(parsed)
    area_ids = (
        area_members(settings, place)
        if (place := conditions.get("place"))
        else None
    )
    metadata = bundle.condition_metadata
    documents = {
        row["dataset_id"]: row
        for row in bundle.documents
        if row["dataset_id"] in identifiers
    }
    cards = []
    counts = dict.fromkeys(("match", "unknown", "outside", "not_checked"), 0)
    for key in identifiers:
        row = metadata[key]
        parts = _condition_parts(key, row, conditions, area_ids)
        status = combine(parts.values()) if conditions else "not_checked"
        if status == "outside":
            return None
        counts[status] += 1
        card = catalog_card(documents[key], row, len(cards) + 1)
        cards.append(
            dict(card, condition_status=status, condition_parts=parts)
        )
    if not withdrawals(settings).ids.isdisjoint(identifiers):
        return None
    return RetrievalResponse(
        request_id=request_id,
        revision=settings.revision,
        catalog_manifest_sha256=bundle.manifest_sha256,
        mode="ai",
        status="ok",
        cards=cards,
        ranking="catalog-selection",
        rerank_status="not_run",
        candidate_count=len(cards),
        warnings=["unknown_condition_results_retained"]
        if counts["unknown"]
        else [],
        timing_ms={},
        context_used=context,
        parsed_conditions=parsed,
        applied_conditions=parsed if conditions else None,
        filter_scope="catalog_selection" if conditions else "none",
        condition_counts=counts,
        relevant_count=None,
    )

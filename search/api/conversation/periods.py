"""Bind relative selections to a public record and its verified period."""

import re
import unicodedata
from calendar import monthrange
from datetime import date, datetime, timedelta, timezone
from heapq import nlargest

from search.catalog.errors import BundleError, ProtocolError
from search.eligibility import EligibilityError
from search.planning.conditions import classify_parts, supplemental_formats
from search.planning.predicates import combine, date_bounds, project

from ..retrieval.engine import executable_conditions, public_conditions
from ..retrieval.index import area_members, place_state
from ..retrieval.results import catalog_card
from ..retrieval.schemas import ConditionCounts, Conditions, RetrievalResponse
from ..shared.catalog import sealed_bundle, withdrawals
from ..shared.dates import Interval
from . import catalog_answers
from .calendar_eras import number, series_title_period
from .choice_grounding import NUMBER_WORD
from .civil_dates import stated_civil_periods
from .decisions import MAX_SHOWN_TITLE_CHARS, ShownPeriod
from .time import month_shift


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


_ADJACENT = re.compile(
    r"(?:(?P<before>上|前)|(?P<after>下|後|后))\s*一?\s*[個个]?\s*"
    r"(?P<unit>期|年度?|版(?:本)?|屆|届|景|筆|笔)"
    r"|\b(?P<direction>previous|preceding|prior|next|following)\s+"
    r"(?:available\s+)?(?P<kind>period|edition|year|issue|version|scene)\b"
    r"|\b(?:edition|issue|scene)\s+(?:immediately\s+)?"
    r"(?P<following>preceding|following)\b",
    re.IGNORECASE,
)
_RANK = re.compile(
    rf"第\s*(?P<han>{NUMBER_WORD})\s*(?:[筆笔景]|[個个份]?(?:結果|结果|資料集))"
    r"|\b(?P<ordinal>first|second|third|fourth|fifth|\d+(?:st|nd|rd|th))"
    r"\s+(?:displayed\s+)?(?:card|record|result|dataset|scene)\b"
    r"|\b(?:card|record|result|dataset)\s*(?:#|number\s+)?\s*(?P<rank>\d+)\b",
    re.IGNORECASE,
)
_COMPARE = re.compile(
    r"並[列排]|并[列排]|一起|[對对]照|比[較较]"
    r"|\b(?:compare|side by side|both|alongside)\b",
    re.IGNORECASE,
)
_RECORD_REFERENCE = re.compile(
    r"(?:[這这那該该此](?:一)?[期筆笔景份]|[它牠]的|同[軌轨]|同一(?:系列|筆|笔))"
    r"|\b(?:this|that|same|shown|displayed)\s+"
    r"(?:series|orbit|record|dataset|card|scene|edition)\b"
    r"|\b(?:its|of it)\b",
    re.IGNORECASE,
)
_SHORT_REQUEST = re.compile(
    r"[\s.!?。！？]*"
    r"(?:(?:請|请)?(?:幫我|帮我)?(?:把|給我|找|查|看)?\s*"
    r"(?:也)?(?:找出來|找出来|查一下|看一下|找找|呢|吧)?"
    r"|(?:please\s+)?(?:(?:show|find|give|look up)\s+)?"
    r"(?:me\s+)?(?:the\s*)?)"
    r"[\s.!?。！？]*",
    re.IGNORECASE,
)
_ORDINALS = ("first", "second", "third", "fourth", "fifth")
_EDITION = re.compile(
    r"第\s*(\d+)\s*[期版屆届]|\b(?:edition|issue)[ ._-]*(\d+)\b", re.I
)
_FILENAME_YEAR = re.compile(r"(?<![a-z0-9])(?:19|20)\d{2}(?![a-z0-9])", re.I)
_COVERAGE = re.compile(
    r"(?:涵[蓋盖](?:期間|时间|時間)?|資料期間|coverage(?: period)?)\s*[:：]",
    re.I,
)


def adjacent_request(query):
    """Read one explicit adjacent period, without treating today as a base."""
    matches = list(_ADJACENT.finditer(unicodedata.normalize("NFKC", query)))
    if len(matches) != 1:
        return None
    match = matches[0]
    direction = (match["direction"] or match["following"] or "").lower()
    offset = 1 if match["after"] or direction in {"next", "following"} else -1
    unit = (match["unit"] or match["kind"] or "").lower()
    if unit in {"筆", "笔"} and not re.search(r"期|同軌|同轨|一景", query):
        return None
    return offset, unit, bool(_COMPARE.search(query))


def _rank(match):
    if ordinal := match["ordinal"]:
        ordinal = ordinal.lower()
        return (
            _ORDINALS.index(ordinal) + 1
            if ordinal in _ORDINALS
            else int(ordinal[:-2])
        )
    try:
        return number(match["han"] or match["rank"])
    except ValueError:
        return 0


def _named_ranks(query, records):
    text = query.casefold()
    return {
        row.rank
        for row in records
        if row.title and row.title.casefold() in text
    }


def refers_to_shown(query, records):
    """Distinguish a record follow-up from a new time-qualified topic."""
    return (
        _RANK.search(query)
        or _named_ranks(query, records)
        or _RECORD_REFERENCE.search(query)
        or _SHORT_REQUEST.fullmatch(_ADJACENT.sub("", query).strip())
    )


def adjacent_record(query, records, focused_rank, planned_rank, current_topic):
    """Use an explicit shown reference before implicit planner context."""
    ranks = {_rank(match) for match in _RANK.finditer(query)}
    ranks.update(_named_ranks(query, records))
    if not ranks:
        if focused_rank:
            ranks = {focused_rank}
        else:
            ranks = {
                row.rank
                for row in records
                if row.title.casefold() == current_topic.casefold()
            }
    if not ranks:
        ranks = {planned_rank}
        if ranks == {None} and len(records) == 1:
            return records[0]
    if len(ranks) == 1:
        return next((row for row in records if row.rank in ranks), None)
    return None


def _resource_interval(row):
    if match := _COVERAGE.search(row.description):
        values = stated_civil_periods(row.description[match.end() :])
        if len(values) == 1:
            low, high = next(iter(values))
            if low <= high:
                return (
                    Interval(
                        start=date.fromordinal(low).isoformat(),
                        end=date.fromordinal(high).isoformat(),
                    ),
                    "description",
                    row.family,
                )
    years = _FILENAME_YEAR.findall(row.name)
    value = row.version_date or (years[0] if len(years) == 1 else None)
    if value:
        return (
            Interval(start=value, end=value),
            "version_date" if row.version_date else "name",
            row.family
            if row.version_date
            else row.family.replace(value, "", 1),
        )
    return None


def _edition(row):
    if row.version_tag:
        return row.family, row.version_tag, "version_tag"
    if match := _EDITION.search(row.name):
        return (
            catalog_answers.filename_version(_EDITION.sub("", row.name))[2],
            match[1] or match[2],
            "name",
        )
    return None


def _adjacent_editions(resources, named, offset):
    groups = {}
    for row in resources:
        if (edition := _edition(row)) is None:
            continue
        family, tag, field = edition
        if re.fullmatch(r"\d+(?:\.\d+)*", tag):
            key = tuple(map(int, tag.split(".")))
            groups.setdefault((family, row.format), []).append(
                (key, row, field)
            )
    if named is not None:
        groups = {
            family: entries
            for family, entries in groups.items()
            if any(row == named for _, row, _ in entries)
        }
    if len(groups) != 1:
        return []
    entries = next(iter(groups.values()))
    anchor = next(
        (key for key, row, _ in entries if row == named),
        max(key for key, _, _ in entries),
    )
    target = (*anchor[:-1], anchor[-1] + offset)
    return [(row, field) for key, row, field in entries if key == target]


def _interval_cadence(interval):
    """A full civil span establishes its own cadence; a timestamp does not."""
    low, high = map(date.fromordinal, interval.compile())
    if low.day == 1 and high.day == monthrange(high.year, high.month)[1]:
        return (high.year - low.year) * 12 + high.month - low.month + 1, 0
    return (0, (high - low).days + 1) if high > low else None


def _cadence_from_dates(intervals, anchor):
    starts = sorted(
        {
            date.fromordinal(row.compile()[0])
            for row in intervals
            if row.precision == anchor.precision
        }
    )
    if len(starts) < 2 or date.fromordinal(anchor.compile()[0]) not in starts:
        return None
    if anchor.precision[0] in {"month", "year"}:
        gaps = {
            (b.year - a.year) * 12 + b.month - a.month
            for a, b in zip(starts, starts[1:])
        }
        return (gaps.pop(), 0) if len(gaps) == 1 else None
    gaps = {(b - a).days for a, b in zip(starts, starts[1:])}
    return (0, gaps.pop()) if len(gaps) == 1 else None


def _shift_date(value, offset, cadence, *, end=False):
    months, days = cadence
    low, high, precision = date_bounds(value)
    current = date.fromordinal(high if end else low)
    shifted = month_shift(current, offset * months)
    if end and current.day == monthrange(current.year, current.month)[1]:
        shifted = shifted.replace(
            day=monthrange(shifted.year, shifted.month)[1]
        )
    shifted += timedelta(days=offset * days)
    return shifted.isoformat()[: {"year": 4, "month": 7, "day": 10}[precision]]


def _adjacent_interval(anchor, cadence, offset, year):
    try:
        if year:
            target = f"{int(anchor.start[:4]) + offset:04d}"
            return Interval(start=target, end=target)
        return Interval(
            start=_shift_date(anchor.start, offset, cadence),
            end=_shift_date(
                anchor.end, offset, cadence, end=anchor.start != anchor.end
            ),
        )
    except (ValueError, OverflowError):
        return None


def _anchor_period(metadata, dated, named):
    if named:
        return named[0]
    if coverage := _period(metadata):
        return coverage
    if dated:
        return max(
            (period for _, (period, _, _) in dated), key=Interval.compile
        )
    stated = metadata.get("temporal", {})
    coverage = metadata.get("title_coverage") or {}
    bounds = stated if any(stated.values()) else coverage
    start, end = bounds.get("start"), bounds.get("end")
    if value := start or end:
        try:
            return Interval(start=start or value, end=end or value)
        except ValueError:
            pass
    return None


def _record_cadence(anchor, dated, named, metadata, shown):
    cohorts = {}
    for row, (period, _, family) in dated:
        if named is None or named[2] == family:
            cohorts.setdefault((family, row.format), []).append(period)
    cadences = {
        cadence
        for rows in cohorts.values()
        if (cadence := _cadence_from_dates(rows, anchor)) is not None
    }
    if len(cadences) == 1:
        return cadences.pop()
    if cadence := _interval_cadence(anchor):
        return cadence
    if family := _series_key(metadata, anchor):
        dates = [anchor]
        dates.extend(
            period
            for row in shown
            if (period := _period(row)) and _series_key(row, period) == family
        )
        if cadence := _cadence_from_dates(dates, anchor):
            return cadence
    return 12, 0


def adjacent_period(query, resources, metadata, shown, offset, unit):
    """Return the verified anchor, target dates, and matching W5 citations."""
    named = catalog_answers._named_resource(query, resources)
    dated = [
        (row, evidence)
        for row in resources
        if (evidence := _resource_interval(row))
    ]
    named_period = next((part for row, part in dated if row == named), None)
    anchor = _anchor_period(metadata, dated, named_period)
    year = unit in {"年", "年度", "year"}
    if not year and (
        anchor is None
        or unit in {"edition", "issue", "version", "版", "版本", "屆", "届"}
    ):
        if tagged := _adjacent_editions(resources, named, offset):
            return anchor, None, tagged
    if anchor is None:
        return None, None, []
    cadence = _record_cadence(anchor, dated, named_period, metadata, shown)
    target = _adjacent_interval(anchor, cadence, offset, year)
    return anchor, target, _matching_resources(target, dated, named_period)


def _matching_resources(target, dated, named):
    if target is None:
        return []
    low, high = target.compile()
    return [
        (row, field)
        for row, (period, field, family) in dated
        if (named is None or family == named[2])
        and _covers_period(period.compile(), low, high, field == "description")
    ]


def _covers_period(bounds, low, high, coverage):
    start, end = bounds
    return (
        low <= start <= end <= high or coverage and start <= low <= high <= end
    )


def period_topic(title, anchor):
    """Remove a verified date from a record title for a series search."""
    for value in dict.fromkeys((anchor.start, anchor.end)):
        for token in sorted(_date_spellings(value), key=len, reverse=True):
            if match := re.search(rf"(?<!\d){re.escape(token)}(?!\d)", title):
                prefix, suffix = title[: match.start()], title[match.end() :]
                subject = (
                    f"{prefix.strip(' _-/')} {suffix.strip(' _-/')}".strip()
                )
                if any(char.isalpha() for char in subject):
                    return subject
    return title


def _series_key(metadata, period):
    if not metadata.get("publisher") or period.start != period.end:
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
    candidates = [
        _select(side, identifiers, metadata, excluded) for side in sides
    ]
    selected = [item for item in candidates if item is not None]
    if len(selected) != len(candidates):
        return None
    if len({key for key, _ in selected}) != len(selected):
        return None
    return selected


def _condition_parts(key, row, conditions, area_ids):
    return classify_parts(
        project(row),
        conditions,
        declared=supplemental_formats(row),
        place_state=place_state(key, row, area_ids, conditions["place"])
        if area_ids is not None
        else None,
    )


def _updated_at(row):
    try:
        stamp = datetime.fromisoformat(row["metadata_modified"])
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return stamp
    except ValueError:
        return datetime.min.replace(tzinfo=timezone.utc)


class BrowseAreaUnavailableError(ValueError):
    """The catalog is readable but browse area membership is unavailable."""


def _browse_area_members(settings, place):
    try:
        return area_members(settings, place)
    except (BundleError, EligibilityError, ProtocolError, OSError, ValueError):
        raise BrowseAreaUnavailableError from None


def browse_search(settings, request, state, request_id, context):
    """Select the newest catalog matches before applying the card limit."""
    bundle = sealed_bundle(settings)
    conditions = executable_conditions(public_conditions(state.model_dump()))
    place = conditions.get("place")
    area_ids = _browse_area_members(settings, place) if place else None
    excluded = withdrawals(settings).ids
    metadata = bundle.condition_metadata
    candidates = (
        row
        for row in bundle.documents
        if (key := row["dataset_id"]) not in excluded
        and (
            not conditions
            or combine(
                _condition_parts(
                    key, metadata[key], conditions, area_ids
                ).values()
            )
            == "match"
        )
    )
    newest = nlargest(
        request.top_k,
        candidates,
        key=lambda row: (_updated_at(row), row["dataset_id"]),
    )
    return selected_search(
        settings,
        bundle,
        [row["dataset_id"] for row in newest],
        state,
        request_id,
        context,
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
    parsed_conditions = Conditions.model_validate(parsed)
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
        parsed_conditions=parsed_conditions,
        applied_conditions=parsed_conditions if conditions else None,
        filter_scope="catalog_selection" if conditions else "none",
        condition_counts=ConditionCounts.model_validate(counts),
        relevant_count=None,
    )

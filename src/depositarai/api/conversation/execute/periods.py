"""Bind relative selections to a public record and its verified period."""

from __future__ import annotations

import re
import unicodedata
from calendar import monthrange
from collections import Counter
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from functools import cached_property
from heapq import nlargest
from typing import Any, NamedTuple

from depositarai.api.conversation import (
    catalog_answers,
)
from depositarai.api.conversation.catalog_records import Resource
from depositarai.api.conversation.dates.calendar_eras import (
    series_title_period,
)
from depositarai.api.conversation.dates.civil_dates import stated_civil_periods
from depositarai.api.conversation.dates.time import month_shift
from depositarai.api.conversation.file_versions import filename_version
from depositarai.api.conversation.turn.subjects import as_browse
from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
)
from depositarai.api.conversation.wire.types import (
    CountSelection,
    SearchState,
    TurnRequest,
)
from depositarai.api.retrieval.card_fields import card_coverage
from depositarai.api.retrieval.conditions import (
    executable_conditions,
    public_conditions,
)
from depositarai.api.retrieval.index import (
    area_members,
    condition_parts,
    inspect_target,
)
from depositarai.api.retrieval.pins import catalog_time
from depositarai.api.retrieval.results import catalog_card
from depositarai.api.retrieval.schemas import (
    ConditionCounts,
    Conditions,
    RetrievalResponse,
)
from depositarai.api.shared.catalog import (
    card_citation,
    sealed_bundle,
    withdrawals,
)
from depositarai.api.shared.config import Settings
from depositarai.api.shared.dates import Interval
from depositarai.api.shared.stages import current_trace
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.choices import CHOICES
from depositarai.catalog.errors import BundleError, ProtocolError
from depositarai.catalog.search_terms import mentions_topic, topic_patterns
from depositarai.conditions.predicates import (
    combine,
    date_bounds,
)
from depositarai.conditions.query import validate_conditions
from depositarai.eligibility import EligibilityError

_Period = tuple[Interval, str, str]

_OLDEST = datetime.min.replace(tzinfo=timezone.utc)


def _period(metadata: Mapping[str, Any]):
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


def _date_spellings(value: str):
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
_EDITION = re.compile(
    r"第\s*(\d+)\s*[期版屆届]|\b(?:edition|issue)[ ._-]*(\d+)\b", re.I
)
_FILENAME_YEAR = re.compile(r"(?<![a-z0-9])(?:19|20)\d{2}(?![a-z0-9])", re.I)
_COVERAGE = re.compile(
    r"(?:涵[蓋盖](?:期間|时间|時間)?|資料期間|coverage(?: period)?)\s*[:：]",
    re.I,
)


def adjacent_request(query: str):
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
    return offset, unit


def _resource_interval(row: Resource):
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


def _edition(row: Resource):
    if row.version_tag:
        return row.family, row.version_tag, "version_tag"
    if match := _EDITION.search(row.name):
        return (
            filename_version(_EDITION.sub("", row.name))[2],
            match[1] or match[2],
            "name",
        )
    return None


def _adjacent_editions(
    resources: Sequence[Resource], named: Resource | None, offset: int
):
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


def _interval_cadence(interval: Interval):
    """A full civil span establishes its own cadence; a timestamp does not."""
    low, high = map(date.fromordinal, interval.compile())
    if low.day == 1 and high.day == monthrange(high.year, high.month)[1]:
        return (high.year - low.year) * 12 + high.month - low.month + 1, 0
    return (0, (high - low).days + 1) if high > low else None


def _cadence_from_dates(intervals: Iterable[Interval], anchor: Interval):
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


def _shift_date(
    value: str, offset: int, cadence: tuple[int, int], *, end: bool = False
):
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


def _adjacent_interval(
    anchor: Interval, cadence: tuple[int, int], offset: int, year: bool
):
    try:
        if year:
            edge = anchor.end if offset > 0 else anchor.start
            target = f"{int((edge or '')[:4]) + offset:04d}"
            return Interval(start=target, end=target)
        return Interval(
            start=_shift_date(anchor.start or "", offset, cadence),
            end=_shift_date(
                anchor.end or "",
                offset,
                cadence,
                end=anchor.start != anchor.end,
            ),
        )
    except (ValueError, OverflowError):
        return None


def _anchor_period(
    metadata: Mapping[str, Any],
    dated: Sequence[tuple[Resource, _Period]],
    named: _Period | None,
):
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


def _record_cadence(
    anchor: Interval,
    dated: Sequence[tuple[Resource, _Period]],
    named: _Period | None,
    metadata: Mapping[str, Any],
    shown: Iterable[Mapping[str, Any]],
):
    # A period spanning several files moves by its own length, even when
    # the files have the same precision as its endpoints.
    span = _interval_cadence(anchor)
    if anchor.start != anchor.end and span:
        return span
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
    if span:
        return span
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


def adjacent_resources(
    query: str,
    resources: Sequence[Resource],
    metadata: Mapping[str, Any],
    shown: Iterable[Mapping[str, Any]],
    offset: int,
    unit: str,
):
    """Return the files of the adjacent period with their citations."""
    named = catalog_answers._named_resource(query, resources)
    dated = [
        (row, evidence)
        for row in resources
        if (evidence := _resource_interval(row))
    ]
    named_period = next((part for row, part in dated if row == named), None)
    anchor = _anchor_period(metadata, dated, named_period)
    year = unit in {"年", "年度", "year"}
    if (
        not year
        and (
            anchor is None
            or unit
            in {"edition", "issue", "version", "版", "版本", "屆", "届"}
        )
        and (tagged := _adjacent_editions(resources, named, offset))
    ):
        return tagged
    if anchor is None:
        return []
    cadence = _record_cadence(anchor, dated, named_period, metadata, shown)
    target = _adjacent_interval(anchor, cadence, offset, year)
    return _matching_resources(target, dated, named_period)


def _matching_resources(
    target: Interval | None,
    dated: Sequence[tuple[Resource, _Period]],
    named: _Period | None,
):
    if target is None:
        return []
    low, high = target.compile()
    return [
        (row, field)
        for row, (period, field, family) in dated
        if (named is None or family == named[2])
        and _covers_period(period.compile(), low, high, field == "description")
    ]


def _covers_period(
    bounds: tuple[int, int], low: int, high: int, coverage: bool
):
    start, end = bounds
    return (
        low <= start <= end <= high or coverage and start <= low <= high <= end
    )


def _series_key(metadata: Mapping[str, Any], period: Interval):
    if not metadata.get("publisher") or period.start != period.end:
        return None
    title = metadata["title"].casefold()
    issue = series_title_period(title, metadata.get("title_coverage"))
    if issue and issue[2] == period.start:
        return metadata["publisher"], issue[:2]
    matches = [
        part
        for part in _date_spellings(period.start or "")
        if len(part) > 4 and title.count(part) == 1
    ]
    if len(matches) != 1:
        return None
    prefix, suffix = title.split(matches[0])
    signature = re.sub(r"[^\w]+", "", prefix + suffix)
    if not signature or len(signature) < 4:
        return None
    return metadata["publisher"], prefix, suffix


@dataclass(frozen=True)
class _BrowseFilters:
    parsed: Conditions
    applied: Conditions
    conditions: Mapping[str, Any]
    area_ids: frozenset[str] | None

    @property
    def missing(self):
        return self.parsed.place != self.applied.place


def _browse_filters(settings: Settings, state: SearchState):
    parsed = Conditions.model_validate(public_conditions(state.model_dump()))
    applied = parsed
    area_ids = None
    if parsed.place:
        try:
            area_ids = area_members(settings, parsed.place)
        except (
            BundleError,
            EligibilityError,
            ProtocolError,
            OSError,
            ValueError,
        ):
            if state.has_map_area:
                return None
            applied = parsed.model_copy(update={"place": None})
    conditions = executable_conditions(applied.model_dump())
    return _BrowseFilters(parsed, applied, conditions, area_ids)


def _browse_selection(
    settings: Settings,
    state: SearchState,
    within: SearchState | None = None,
):
    """Prepare one selection before pagination, including unknowns."""
    bundle = sealed_bundle(settings)
    filters = _browse_filters(settings, state)
    if filters is None or within is not None and filters.missing:
        return None
    previous = None
    if within is not None:
        previous = _browse_filters(settings, as_browse(within))
        if previous is None or previous.missing:
            return None
    excluded = withdrawals(settings).ids
    inspect_target(bundle, filters.conditions, filters.area_ids, excluded)
    groups = [
        group for group in (filters, previous) if group and group.conditions
    ]
    return bundle, filters, excluded, groups


_PUBLISHER = next(choice for choice in CHOICES if choice.name == "publisher")
_LIMIT = 10


def _publishers(rows: list[Mapping[str, Any]], lang: int):
    counts: Counter[str] = Counter()
    missing = 0
    for row in rows:
        labels = set(_PUBLISHER.values(row))
        counts.update(labels)
        missing += not labels
    if not counts:
        return (
            "這些資料集都沒有標示發布者。",
            "None of them names a publisher.",
        )[lang]
    largest = max(counts.values())
    leaders = sorted(k for k, n in counts.items() if n == largest)
    names = ("、", ", ")[lang].join(leaders[:_LIMIT])
    if len(leaders) > _LIMIT:
        names += ("（僅列前 10 個）", " (first 10 only)")[lang]
    each_zh, each_en = ("各 ", " each") if len(leaders) > 1 else ("", "")
    text = (
        f"發布最多的是 {names}（{each_zh}{largest:,} 筆）。",
        f"The largest number comes from {names} ({largest:,}{each_en}).",
    )[lang]
    if missing:
        text += (
            f"有 {missing:,} 筆沒有標示發布者。",
            f" {missing:,} {_verb(missing, 'name')} no publisher.",
        )[lang]
    return text


def _years(rows: list[Mapping[str, Any]], lang: int):
    spans = []
    for row in rows:
        period = card_coverage(row)
        if period["status"] == "complete":
            spans.append((int(period["start"][:4]), int(period["end"][:4])))
    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1] + 1:
            first, last = merged.pop()
            merged.append((first, max(end, last)))
        else:
            merged.append((start, end))
    years = ("、", ", ")[lang].join(
        str(a) if a == b else f"{a}–{b}" for a, b in merged[:_LIMIT]
    )
    if len(merged) > _LIMIT:
        years += ("（僅列前 10 段）", " (first 10 ranges only)")[lang]
    if not years:
        return (
            "這些資料集都沒有標示完整的期間。",
            "None of them gives a complete period.",
        )[lang]
    text = (
        f"依目錄記載，涵蓋的年份是 {years}。",
        f"According to their records, they cover {years}.",
    )[lang]
    if missing := len(rows) - len(spans):
        text += (
            f"有 {missing:,} 筆沒有標示完整的期間。",
            f" {missing:,} {_verb(missing, 'give')} no complete period.",
        )[lang]
    return text


def _verb(count: int, word: str):
    return word + "s" if count == 1 else word


def _total(count: int, unknown: int, basis: str, lang: int):
    """Say how many datasets match, and what was counted."""
    if not basis:
        return (
            f"目錄共有 {count:,} 筆資料集。",
            f"The catalog has {count:,} datasets.",
        )[lang]
    noun = "dataset" if count == 1 else "datasets"
    text = (
        f"有 {count:,} 筆資料集符合：{basis}。",
        f"{count:,} {noun} {'matches' if count == 1 else 'match'}: {basis}.",
    )[lang]
    if not count:
        text = (
            f"沒有資料集符合：{basis}。",
            f"No dataset matches: {basis}.",
        )[lang]
    if unknown:
        others = f"{unknown:,} more"
        if not count:
            text = (
                f"沒有確認符合的資料集：{basis}。",
                f"No confirmed match: {basis}.",
            )[lang]
            others = "1 dataset" if unknown == 1 else f"{unknown:,} datasets"
        text += (
            f"另有 {unknown:,} 筆的資訊不足，無法確認是否符合。",
            f" {others} can’t be checked, because the catalog doesn’t say"
            f" enough about {'it' if unknown == 1 else 'them'}.",
        )[lang]
    return text


@dataclass(frozen=True)
class CountTopic:
    """A verified reference or alternative spellings of a subject."""

    forms: Sequence[str] = ()
    reference_ids: Sequence[str] = ()
    quoted: Sequence[str] = ()

    @cached_property
    def patterns(self):
        return topic_patterns(self.forms, quoted=self.quoted)


@dataclass(frozen=True)
class CountScan:
    """The answer and its first page from one catalog and withdrawal set."""

    answer: str
    confirmed: int
    identifiers: list[str]
    manifest: str
    excluded: frozenset[str]


class CountSummary(NamedTuple):
    kind: str
    lang: int
    basis: str


def count_catalog(
    settings: Settings,
    state: SearchState,
    topic: CountTopic,
    kind: str,
    lang: int,
    basis: str,
    *,
    within: SearchState | None = None,
):
    """Count the whole catalog. `basis` names what was counted."""
    scan = scan_count(
        settings, state, topic, CountSummary(kind, lang, basis), within=within
    )
    return scan.answer, scan.confirmed


def scan_count(
    settings: Settings,
    state: SearchState,
    topic: CountTopic,
    summary: CountSummary,
    *,
    within: SearchState | None = None,
    limit: int = 0,
):
    kind, lang, basis = summary
    selection = _browse_selection(settings, as_browse(state), within)
    if selection is None or selection[1].missing:
        raise EligibilityError("count conditions unavailable")
    bundle, _, excluded, groups = selection
    if (
        not limit
        and kind == "count"
        and not (groups or topic.forms or topic.reference_ids)
    ):
        count = len(bundle.documents) - len(bundle.by_id.keys() & excluded)
        answer = _total(count, 0, basis, lang)
        ids = []
    else:
        candidates = _candidates(bundle, excluded, groups, topic)
        answer, count, ids = _summarize_count(
            bundle, candidates, kind, lang, basis, limit
        )
    if withdrawals(settings).ids != excluded:
        raise EligibilityError("withdrawals changed during count")
    return CountScan(answer, count, ids, bundle.manifest_sha256, excluded)


def _summarize_count(
    bundle: CatalogBundle,
    candidates: Iterable[tuple[bool, Mapping[str, Any]]],
    kind: str,
    lang: int,
    basis: str,
    limit: int,
    shown: Collection[str] = (),
):
    totals: Counter[bool] = Counter()
    rows: list[Mapping[str, Any]] = []
    matches = _confirmed(bundle, candidates, totals, rows, kind)
    ids = _newest(matches, limit, shown) if limit else []
    if not limit:
        for _ in matches:
            pass
    answer = _total(totals[True], totals[False], basis, lang)
    if rows and kind == "top_publisher":
        answer += ("", " ")[lang] + _publishers(rows, lang)
    elif rows and kind == "years":
        answer += ("", " ")[lang] + _years(rows, lang)
    return answer, totals[True], ids


def _confirmed(
    bundle: CatalogBundle,
    candidates: Iterable[tuple[bool, Mapping[str, Any]]],
    totals: Counter[bool],
    rows: list[Mapping[str, Any]],
    kind: str,
):
    trace = current_trace.get()
    target = trace.explanation if trace else None
    for match, doc in candidates:
        key = doc["dataset_id"]
        if target and key == target.dataset_id:
            target.counted = match
        totals[match] += 1
        if match:
            if kind != "count":
                rows.append(bundle.condition_metadata[key])
            yield match, doc


def _newest(
    candidates: Iterable[tuple[bool, Mapping[str, Any]]],
    limit: int,
    shown: Collection[str] = (),
):
    """Choose the newest, after those that the page already shows."""

    def priority(item: tuple[bool, Mapping[str, Any]]):
        matched, row = item
        key = row["dataset_id"]
        updated = catalog_time(row["metadata_modified"]) or _OLDEST
        return key in shown, matched, updated, key

    return [
        row["dataset_id"]
        for _, row in nlargest(limit, candidates, key=priority)
    ]


def _shown(request: TurnRequest | ConditionEditRequest):
    more = isinstance(request, ConditionEditRequest)
    return request.shown_ids if more else ()


def browse_search(
    settings: Settings,
    request: TurnRequest | ConditionEditRequest,
    state: SearchState,
    request_id: str,
    context: dict[str, str] | None,
):
    """Select matches first, then unconfirmed rows, newest in each group."""
    selection = _browse_selection(settings, state)
    if selection is None:
        return None
    bundle, filters, excluded, groups = selection
    # Never turn a failed only filter into a list of the entire catalog.
    failed = filters.missing and not groups
    candidates = () if failed else _candidates(bundle, excluded, groups)
    return _selected_search(
        settings,
        bundle,
        _newest(candidates, request.top_k, _shown(request)),
        request_id,
        context,
        filters,
    )


def browse_count(
    settings: Settings,
    request: TurnRequest | ConditionEditRequest,
    count: CountSelection,
    request_id: str,
    context: dict[str, str] | None,
    topic: CountTopic,
    scan: CountScan | None = None,
):
    """Reuse the first scan unless the catalog or withdrawals changed."""
    selection = _browse_selection(settings, count.scope)
    if selection is None or selection[1].missing:
        return None
    bundle, filters, excluded, groups = selection
    if (
        not scan
        or scan.manifest != bundle.manifest_sha256
        or scan.excluded != excluded
    ):
        candidates = _candidates(bundle, excluded, groups, topic)
        answer, confirmed, ids = _summarize_count(
            bundle,
            candidates,
            count.kind,
            count.lang,
            count.basis,
            request.top_k,
            _shown(request),
        )
        scan = CountScan(
            answer, confirmed, ids, bundle.manifest_sha256, excluded
        )
    page = _selected_search(
        settings,
        bundle,
        scan.identifiers,
        request_id,
        context,
        filters,
    )
    if page is None or withdrawals(settings).ids != excluded:
        return None
    page.more_relevant = scan.confirmed > len(page.cards)
    return page, scan.answer


def _candidates(
    bundle: CatalogBundle,
    excluded: frozenset[str],
    groups: Sequence[_BrowseFilters],
    topic: CountTopic | None = None,
):
    metadata = bundle.condition_metadata
    documents = bundle.documents
    if topic and topic.reference_ids:
        documents = tuple(
            bundle.by_id[key]
            for key in dict.fromkeys(topic.reference_ids)
            if key in bundle.by_id
        )
        # The verified owners already settle the subject.
        topic = None
    for row in documents:
        key = row["dataset_id"]
        # A word in extracted file text alone cannot count toward the total.
        if key in excluded or (
            topic and topic.forms and not mentions_topic(row, topic.patterns)
        ):
            continue
        if not groups:
            yield True, row
            continue
        status = combine(
            part
            for group in groups
            for part in condition_parts(
                key, metadata[key], group.conditions, group.area_ids
            ).values()
        )
        if status != "outside":
            yield status == "match", row


def _selected_search(
    settings: Settings,
    bundle: CatalogBundle,
    identifiers: Sequence[str],
    request_id: str,
    context: dict[str, str] | None,
    filters: _BrowseFilters,
):
    """Use the same membership for selection and card labels."""
    conditions, area_ids = filters.conditions, filters.area_ids
    metadata = bundle.condition_metadata
    documents = bundle.by_id
    cards = []
    wanted = set(conditions.get("formats", {}).get("include", ()))
    time = conditions.get("time")
    interval = validate_conditions({"time": time})["time"] if time else None
    counts = dict.fromkeys(("match", "unknown", "outside", "not_checked"), 0)
    for key in identifiers:
        row = metadata[key]
        parts = condition_parts(key, row, conditions, area_ids)
        status = combine(parts.values()) if conditions else "not_checked"
        if status == "outside":
            return None
        counts[status] += 1
        card = catalog_card(
            documents[key],
            row,
            len(cards) + 1,
            display=bundle.display.get(key),
            wanted_formats=wanted,
            interval=interval,
            place=conditions.get("place"),
        )
        if citation := card_citation(
            settings, key, bundle.display.get(key, {})
        ):
            card["citation"] = citation
        cards.append(
            dict(card, condition_status=status, condition_parts=parts)
        )
    if not withdrawals(settings).ids.isdisjoint(identifiers):
        return None
    warnings = []
    if filters.missing:
        warnings.append("condition_filter_unavailable")
    if counts["unknown"]:
        warnings.append("unknown_condition_results_retained")
    return RetrievalResponse.model_validate(
        {
            "request_id": request_id,
            "revision": settings.revision,
            "catalog_manifest_sha256": bundle.manifest_sha256,
            "mode": "ai",
            "status": "ok",
            "cards": cards,
            "ranking": "catalog-selection",
            "rerank_status": "not_run",
            "candidate_count": len(cards),
            "warnings": warnings,
            "timing_ms": {},
            "context_used": context,
            "parsed_conditions": filters.parsed,
            "applied_conditions": filters.applied if conditions else None,
            "filter_scope": "catalog_selection" if conditions else "none",
            "condition_counts": ConditionCounts.model_validate(counts),
            "relevant_count": None,
        }
    )

"""Count the datasets that fit the conditions, and list them."""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import cached_property
from heapq import nlargest
from typing import Any, NamedTuple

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
from depositarai.api.retrieval.facets import result_facets
from depositarai.api.retrieval.index import (
    area_members,
    condition_parts,
    inspect_target,
)
from depositarai.api.retrieval.pins import catalog_time
from depositarai.api.retrieval.results import catalog_card, label_period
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
from depositarai.api.shared.stages import current_explanation
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.choices import CHOICES, empty_choices
from depositarai.catalog.errors import BundleError, ProtocolError
from depositarai.catalog.search_terms import mentions_topic, topic_patterns
from depositarai.conditions.predicates import combine
from depositarai.conditions.query import validate_conditions
from depositarai.eligibility import EligibilityError

_OLDEST = datetime.min.replace(tzinfo=timezone.utc)


@dataclass(frozen=True)
class _BrowseFilters:
    parsed: Conditions
    applied: Conditions
    conditions: Mapping[str, Any]
    area_ids: frozenset[str] | None

    @property
    def place_unavailable(self):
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
    if filters is None or within is not None and filters.place_unavailable:
        return None
    previous = None
    if within is not None:
        previous = _browse_filters(settings, as_browse(within))
        if previous is None or previous.place_unavailable:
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
    if selection is None or selection[1].place_unavailable:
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
    ids = _page_ids(matches, limit, shown) if limit else []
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
    target = current_explanation()
    for match, doc in candidates:
        key = doc["dataset_id"]
        if target and key == target.dataset_id:
            target.counted = match
        totals[match] += 1
        if match:
            if kind != "count":
                rows.append(bundle.condition_metadata[key])
            yield match, doc


def _page_ids(
    candidates: Iterable[tuple[bool, Mapping[str, Any]]],
    limit: int,
    shown: Collection[str],
):
    """Choose what the page already shows, then matches, then the newest."""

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
    failed = filters.place_unavailable and not groups
    candidates = () if failed else _candidates(bundle, excluded, groups)
    ids = _page_ids(candidates, request.top_k + 1, _shown(request))
    page = _selected_search(
        settings,
        bundle,
        ids[: request.top_k],
        request_id,
        context,
        filters,
    )
    if page is not None:
        page.more_relevant = len(ids) > request.top_k
    return page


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
    if selection is None or selection[1].place_unavailable:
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
        card.update(condition_status=status, condition_parts=parts)
        label_period(card, time)
        cards.append(card)
    if not withdrawals(settings).ids.isdisjoint(identifiers):
        return None
    warnings = []
    if filters.place_unavailable:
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
            "facets": result_facets(
                [metadata[key] for key in identifiers],
                conditions,
                empty_choices(metadata),
            ),
            "filter_scope": "catalog_selection" if conditions else "none",
            "condition_counts": ConditionCounts.model_validate(counts),
            "relevant_count": None,
        }
    )

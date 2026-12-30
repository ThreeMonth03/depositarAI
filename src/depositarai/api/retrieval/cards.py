"""Select and label the displayed cards from the verified ranking."""

import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from depositarai.api.shared.catalog_limits import MAX_MATCHING_COLUMNS
from depositarai.api.shared.stages import (
    current_explanation,
    first_dataset_rank,
)
from depositarai.catalog.names import WORDS, word_lines
from depositarai.catalog.query import HAN
from depositarai.catalog.resources import split_column
from depositarai.catalog.search_terms import (
    column_terms,
    column_words,
    literal_text,
)
from depositarai.conditions.predicates import time_relation
from depositarai.conditions.query import is_map_area, validate_conditions

from .candidates import SearchHints
from .card_fields import separate_copies
from .facets import FacetLabels
from .languages import translated_forms
from .pins import pin_first
from .ranking import ordered_rows
from .results import ValidatedSearch, add_card_facts
from .schemas import RetrievalText
from .search_run import SearchRun


def _keep_map_candidates(
    rows: Sequence[Mapping[str, Any]],
    parts: Mapping[str, Mapping[str, str]],
    limit: int,
    reserved: frozenset[str] | set[str] = frozenset(),
):
    """Make room for both map result groups within the returned-card limit."""
    selected = _reserve_ids(rows, reserved, limit)
    if limit < 2 or len(selected) < limit:
        return selected
    first = parts[selected[0]["dataset_id"]]["place"]
    if any(parts[row["dataset_id"]]["place"] != first for row in selected):
        return selected
    other = next(
        (row for row in rows if parts[row["dataset_id"]]["place"] != first),
        None,
    )
    if other is not None:
        for index in reversed(range(len(selected))):
            if selected[index]["dataset_id"] not in reserved:
                kept = {row["dataset_id"] for row in selected}
                kept.remove(selected[index]["dataset_id"])
                kept.add(other["dataset_id"])
                return [row for row in rows if row["dataset_id"] in kept]
    return selected


def _distinct_first(
    rows: Sequence[Mapping[str, Any]], result: Mapping[str, Any]
):
    """Defer copies only within their relevance and condition group."""
    relevant = result.get("_relevant", set())
    states = result.get("_condition_states", {})
    parts = result.get("_condition_parts", {})
    groups: dict[tuple[bool, str, str], list[int]] = {}
    for index, row in enumerate(rows):
        key = row["dataset_id"]
        group = (
            key in relevant,
            states.get(key, ""),
            parts.get(key, {}).get("place", ""),
        )
        groups.setdefault(group, []).append(index)

    ordered = list(rows)
    for indices in groups.values():
        first, copies = separate_copies(
            ((i, rows[i].get("presentation")) for i in indices), set()
        )
        for slot, index in zip(indices, first + copies, strict=True):
            ordered[slot] = rows[index]
    return ordered


def _reserve_ids(
    rows: Sequence[Mapping[str, Any]],
    ids: set[str] | frozenset[str],
    limit: int,
):
    """Keep the highest ranked verified IDs and fill the other places."""
    if not ids:
        return rows[:limit]
    available = max(0, limit - len(ids))
    selected = []
    for row in rows:
        if row["dataset_id"] in ids:
            selected.append(row)
        elif available:
            selected.append(row)
            available -= 1
    return selected[:limit]


def _explain_cuts(
    ranked: Sequence[Mapping[str, Any]],
    pool: Sequence[Mapping[str, Any]],
    limit: int,
):
    """Tell explain-search where its dataset stood before each cut."""
    explanation = current_explanation()
    if explanation is not None:
        explanation.pool_limit = limit
        explanation.pool_rank = first_dataset_rank(
            ranked, explanation.dataset_id
        )
        explanation.card_rank = first_dataset_rank(
            pool, explanation.dataset_id
        )


def _count_pool(rows: Sequence[Mapping[str, Any]], result: dict[str, Any]):
    result["candidate_count"] = len(rows)
    states = result.get("_condition_states")
    counts = result["condition_counts"]
    for row in rows:
        status = "not_checked"
        if states is not None:
            status = states[row["dataset_id"]]
        counts[status] += 1
    if counts["unknown"]:
        # First, as when conditions were counted before ranking.
        result["warnings"].insert(0, "unknown_condition_results_retained")


def render_cards(
    run: SearchRun,
    found: ValidatedSearch,
    limit: int,
    hints: SearchHints,
    facets: FacetLabels,
):
    """Count the pool up to limit before returning the top_k cards."""
    request, result = run.request, run.result
    reserved = pin_first(
        request, result, found.rows, hints.literal_query, hints.exact_ids
    )
    rows = _distinct_first(ordered_rows(found.rows, result), result)
    map_area = is_map_area(request.conditions.place)
    if map_area:
        page = _keep_map_candidates(
            rows, result["_condition_parts"], request.top_k, reserved
        )
        pool = page
    else:
        pool = _reserve_ids(rows, reserved, limit)
        page = _reserve_ids(pool, reserved, request.top_k)
    # A map search has no pool of its own, only the cut of the page.
    _explain_cuts(rows, rows if map_area else pool, limit)
    _count_pool(pool, result)
    if hints.literal_query is None:
        result.pop("_pinned_first", None)
    relevant = result.get("_relevant")
    if relevant is None:
        result["more_relevant"] = len(rows) > len(page)
    else:
        shown = {row["dataset_id"] for row in page}
        result["relevant_count"] = len(relevant & shown)
        if request.top_k < limit:
            # Count against the full strong set before the map exchange.
            result["more_relevant"] = bool(relevant - shown)

    _label_cards(
        result,
        ValidatedSearch(tuple(page)),
        facets,
        ColumnQuery(
            hints.literal_query or request.query,
            request,
            saved=hints.column_subject,
        ),
    )
    facets.add_facets(result, run.facet_rows)


def _label_cards(
    result: dict[str, Any],
    found: ValidatedSearch,
    facets: FacetLabels,
    query: "ColumnQuery",
):
    """Attach condition labels, scores and facets in final card order."""
    states = result.get("_condition_states", {})
    parts = result.get("_condition_parts", {})
    result["cards"] = found.cards()
    metadata = facets.metadata or {}
    applied = result["applied_conditions"] or {}
    time = applied.get("time")
    asked = {side: time[side] for side in ("start", "end")} if time else None
    interval = validate_conditions({"time": asked})["time"] if asked else None
    for card, row in zip(result["cards"], found.rows, strict=True):
        identifier = card["dataset_id"]
        if organization := row["organization_id"]:
            card["organization_id"] = organization
        card["condition_status"] = states.get(identifier, "not_checked")
        card["condition_parts"] = parts.get(identifier, {})
        add_card_facts(
            card,
            row,
            metadata.get(identifier, {}),
            applied.get("place"),
            interval,
        )
        for resource in card["resource_context"]:
            query.label(resource)
        if (
            asked
            and card["condition_parts"].get("time") == "match"
            and (relation := time_relation(card["temporal_coverage"], asked))
        ):
            card["time_relation"] = relation
    scores = result.get("_scores")
    if scores is not None:
        result["rerank_scores"] = [
            scores[card["dataset_id"]] for card in result["cards"]
        ]


_CODE = re.compile(r"[A-Z]{2,3}")


# The words that the index leaves out, too.
_STOPWORDS = frozenset(
    word
    for path in WORDS.glob("en/stopwords.txt")
    for _, word in word_lines(path)
)


def _contains(phrase: str, text: str):
    # Han text can continue on either side of the name without spaces.
    left = "" if HAN.match(phrase) else " "
    right = "" if HAN.fullmatch(phrase[-1]) else " "
    return left + phrase + right in f" {text} "


@dataclass(frozen=True)
class _Form:
    phrase: str
    terms: set[str]

    @classmethod
    def read(cls, text: str):
        words = column_words(text)
        phrase = " ".join(map(literal_text, words))
        # 砷 can be a whole name. Within one, a single character says little.
        if HAN.fullmatch(phrase):
            return cls(phrase, {phrase})
        return cls(phrase, column_terms(words) - _STOPWORDS)

    def strongest(self, names: Sequence["_Form | None"]):
        scores = [self.score(name) if name else (0, 0) for name in names]
        top = max(scores, default=(0, 0))
        if top[0]:
            return [i for i, score in enumerate(scores) if score == top]
        return []

    def score(self, name: "_Form"):
        shared = self.terms & name.terms
        if not shared:
            return (0, 0)
        if self.phrase == name.phrase:
            return (3, 0)
        if _contains(name.phrase, self.phrase):
            return (2, len(name.terms))
        if _contains(self.phrase, name.phrase):
            return (1, len(shared))
        # A qualifier can distinguish two phrases, but a shared stem
        # alone cannot establish that chlorophyll-a means chlorophyll b.
        if any(len(word) == 1 for word in name.phrase.split()):
            return (0, 0)
        if len(shared) == 1 and len(self.terms) > 1 and " " in name.phrase:
            return (0, 0)
        return (1, len(shared))


class ColumnQuery:
    """Compare the visitor's spelling and the translation independently."""

    def __init__(
        self,
        literal: str,
        request: RetrievalText,
        *,
        saved: RetrievalText | None = None,
    ):
        self.literal = unicodedata.normalize("NFKC", literal)
        self.written = set(column_words(self.literal))
        original = _Form.read(self.literal)
        self.forms = [original]
        # The planner can remove asking words, but a topic with lost
        # punctuation must never turn PM2.5 into a match for PM2.
        subject = saved or request
        topic = _Form.read(subject.query)
        if topic.phrase and (
            saved or _contains(topic.phrase, original.phrase)
        ):
            self.forms.append(topic)
        if forms := translated_forms(subject):
            self.forms.append(_Form.read(forms[0]))

    def label(self, resource: dict[str, Any]):
        if resource["format"] == "CSV":
            matches = self.matches(resource["columns"])
            if matches:
                resource["matching_columns"] = matches

    def matches(self, columns: Sequence[str]):
        headers = [split_column(column) for column in columns]
        units = {
            unit
            for name, unit in headers
            if not _CODE.fullmatch(name.strip())
            and unit
            and re.search(rf"(?<!\w){re.escape(unit)}(?![\w/])", self.literal)
        }
        names = [
            _Form.read(name) if self._eligible(name, unit, units) else None
            for name, unit in headers
        ]
        # Reserve places in order of evidence, then return file indices.
        # A stronger translation cannot displace the visitor's own words.
        indices = dict.fromkeys(
            i for form in self.forms for i in form.strongest(names)
        )
        return sorted(list(indices)[:MAX_MATCHING_COLUMNS])

    def _eligible(self, name: str, unit: str, units: set[str]):
        code = name.strip()
        if not _CODE.fullmatch(code):
            return not units or not unit or unit in units
        # A bare abbreviation can have several meanings even in one file.
        # The written unit must belong to this occurrence of the code.
        if not unit or code not in self.written:
            return False
        value = re.escape(unit)
        return bool(
            re.search(
                rf"(?<![a-zA-Z0-9_]){code}"
                rf"(?:\s*\(\s*{value}\s*\)|\s*\[\s*{value}\s*\]"
                rf"|\s+(?:in\s+)?{value}(?![\w/·*^]))",
                self.literal,
            )
        )

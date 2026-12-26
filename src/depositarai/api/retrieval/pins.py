"""Select verified first-card promotions after scoring."""

import re
import unicodedata
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from depositarai.api.shared.catalog_limits import MAX_PUBLIC_KEYS
from depositarai.api.shared.title_matching import TITLE_TERM, distinctive_title

from .ranking import ordered_rows

if TYPE_CHECKING:
    from .schemas import RetrievalRequest

_DATE_IDENTIFIER = re.compile(r"[12][0-9]{3}(?:-[0-9]{2,4}){0,2}")
_SEARCH_VERB = (
    r"^(?:(?:請|请)?(?:幫我|帮我)?(?:尋找|找|搜尋|搜索|查詢|查询)|"
    r"(?:(?:please |can you )?(?:find|locate|show me|search for|look for) )"
    r"(?:the )?)"
)
_TITLE_QUOTES = ' "“”《》「」『』«»?？.。!！'
_TITLE_WRAPPER = re.compile(
    rf"{_SEARCH_VERB}"
    r"|(?:的?(?:資料集|资料集)| dataset)[?？.。!！]*$"
    # A trailing version exclusion is a filter on the requested title.
    r"|(?:[,;。]\s*|[.!?]\s+|\bbut\s+)"
    r"(?:不要|排除|不含|not\s+|without\s+|excluding\s+|exclude\s+|"
    r"except\s+(?:for\s+)?)\s*(?:the\s+)?(?:versions?\s+)?"
    r"v?[0-9]{1,3}(?:\.[0-9]{1,3}){0,2}\.(?:[0-9]{1,3}|x|\*)"
    r"(?:\s*(?:的?版本?|versions?|builds?|releases?))?[?？.。!！]*$"
)
# One unmatched content term can accompany a title of four terms.
_MIN_TITLE_COVERAGE = 0.8


def _literal(text: str):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def _bounded_identifier(query: str, value: str):
    return bool(
        re.search(
            rf"(?<![a-z0-9_.-]){re.escape(value)}(?![a-z0-9_-]|\.[a-z0-9])",
            query,
        )
    )


def _exact_title(query: str, title: str):
    if query == title:
        return True
    if not distinctive_title(title) and len(title.split()) < 2:
        return bool(title) and any(
            left + title + right in query
            for left, right in ('""', "“”", "《》", "「」", "『』", "«»")
        )
    start = r"(?<![a-z0-9])" if title[0].isascii() else ""
    end = r"(?![a-z0-9])" if title[-1].isascii() else ""
    return bool(re.search(start + re.escape(title) + end, query))


def _exact_slug(query: str, slug: str):
    if query == slug:
        return True
    return (
        not _DATE_IDENTIFIER.fullmatch(slug)
        and bool(re.search(r"[0-9_-]", slug))
        and len(slug) >= 5
        and _bounded_identifier(query, slug)
    ) or _bounded_identifier(query, "/dataset/" + slug)


def _exact_identifier(
    row: Mapping[str, Any], query: str, exact_ids: Collection[str] | None
):
    if exact_ids is not None:
        return row["dataset_id"] in exact_ids
    return _bounded_identifier(query, row["dataset_id"]) or _exact_slug(
        query, _literal(row["name"])
    )


def _title_terms(text: str):
    return Counter(TITLE_TERM.findall(_TITLE_WRAPPER.sub("", text)))


def _title_coverage(
    query: str, title: str, terms: Counter[str], requested: str
):
    if title == query or (title == requested and distinctive_title(title)):
        return 1.0
    if not _exact_title(query, title):
        return 0.0
    return sum((terms & _title_terms(title)).values()) / max(
        1, sum(terms.values())
    )


def catalog_time(value: str):
    """Read a time of the catalog, which leaves out that it is UTC."""
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError:
        return None
    return stamp if stamp.tzinfo is not None else stamp.replace(tzinfo=UTC)


def _title_tie(rows: Sequence[Mapping[str, Any]], relevant: Collection[str]):
    if len(rows) == 1:
        return rows[0]["dataset_id"]
    if len({_literal(row["title"]) for row in rows}) != 1:
        return None
    # Stock CKAN discards submitted metadata_created on create and update.
    created = [
        (stamp, row["dataset_id"])
        for row in rows
        if (stamp := catalog_time(row["metadata_created"])) is not None
    ]
    # The ID breaks equal times only within the relevance cutoff.
    if len(created) == len(rows):
        created.sort()
        oldest, selected = created[0]
        if selected in relevant or oldest != created[1][0]:
            return selected
    return None


def _title_candidate(
    rows: Sequence[Mapping[str, Any]],
    query: str,
    result: Mapping[str, Any],
    relevant: Collection[str],
):
    terms = _title_terms(query)
    # "Atlas Dataset" can be the whole title or ask for the "Atlas" dataset.
    named = re.sub(_SEARCH_VERB, "", query).strip(_TITLE_QUOTES)
    requested = _TITLE_WRAPPER.sub("", query).strip(_TITLE_QUOTES)
    by_coverage = {}
    for row in rows:
        if _verified_conditions(result, row["dataset_id"]):
            title = _literal(row["title"])
            coverage = _title_coverage(query, title, terms, requested)
            if title == named and distinctive_title(title):
                coverage = 1.0
            if coverage >= _MIN_TITLE_COVERAGE:
                by_coverage.setdefault(coverage, []).append(row)
    if not by_coverage:
        return None
    best = by_coverage[max(by_coverage)]
    for wanted in (named, requested):
        if literal := [r for r in best if _literal(r["title"]) == wanted]:
            return _title_tie(literal, relevant)
    return _title_tie(best, relevant)


def _verified_conditions(result: Mapping[str, Any], identifier: str):
    states = result.get("_condition_states")
    return states is None or states.get(identifier) == "match"


def _exact_pin(
    rows: Sequence[Mapping[str, Any]],
    query: str,
    exact_ids: Collection[str] | None,
    result: Mapping[str, Any],
):
    """Select an explicit identifier or eligible title match."""
    identifiers = [
        row["dataset_id"]
        for row in rows
        if _exact_identifier(row, query, exact_ids)
    ]
    if identifiers:
        if len(identifiers) == 1 and _verified_conditions(
            result, identifiers[0]
        ):
            return identifiers[0]
        return None
    relevant = result.get("_relevant")
    if relevant is not None:
        return _title_candidate(rows, query, result, relevant)
    return None


def _verified_subject(
    request: "RetrievalRequest",
    result: Mapping[str, Any],
    first: Mapping[str, Any],
    rows: Sequence[Mapping[str, Any]],
    literal_query: str | None,
):
    """Qualify a unique literal subject with independently matched evidence."""
    identifier = first["dataset_id"]
    parts = result.get("_condition_parts", {}).get(identifier, {})
    if not _verified_conditions(result, identifier):
        return False
    if not (
        parts.get("time") == "match"
        or any(
            parts.get(field) == "match"
            and (group := getattr(request.conditions, field))
            and group.include
            for field in ("formats", "extensions")
        )
    ):
        return False
    subject = _literal(request.query)
    # The planned subject must be present in the user's wording. A translated
    # or narrowed topic alone cannot establish this kind of exact match.
    if literal_query and not _exact_title(literal_query, subject):
        return False
    matches = []
    for row in rows:
        title = _literal(row["title"])
        if title != subject and _exact_title(title, subject):
            matches.append(row["dataset_id"])
    return matches == [identifier]


def pin_first(
    request: "RetrievalRequest",
    result: dict[str, Any],
    rows: Sequence[Mapping[str, Any]],
    literal_query: str | None,
    exact_ids: Collection[str] | None,
):
    """Promote a single match or reserve verified IDs at their own scores."""
    if not rows:
        return set()
    # Only the verified lookup path can reserve several places. An ID
    # mentioned in passing must not promote a weak result.
    if exact_ids and 1 < len(exact_ids) <= MAX_PUBLIC_KEYS:
        return {
            row["dataset_id"]
            for row in rows
            if row["dataset_id"] in exact_ids
            and _verified_conditions(result, row["dataset_id"])
        }
    if result["rerank_status"] != "applied" and not exact_ids:
        return set()
    literal = _literal(literal_query) if literal_query else None
    pinned = _exact_pin(
        rows, literal or _literal(request.query), exact_ids, result
    )
    relevant = result.get("_relevant")
    if relevant is not None and not relevant and not pinned:
        first = ordered_rows(rows, result)[0]
        if _verified_subject(request, result, first, rows, literal):
            pinned = first["dataset_id"]
    if pinned:
        result["_pinned_first"] = pinned
        if relevant is not None:
            relevant.add(pinned)
    return set()

"""Compile literal searches and validated
conditions into one OpenSearch query.
"""

import math
from collections.abc import Mapping, Sequence
from functools import lru_cache
from typing import Any, Literal

from depositarai.catalog import spatial
from depositarai.catalog.embedding import DIMENSIONS
from depositarai.catalog.policy import (
    CATALOG_LABEL,
    CATALOG_SEARCH_ROLE,
    CATALOG_VIRTUAL_HOST,
)
from depositarai.catalog.query import HAN, MAX_TOP_K, normalize_query
from depositarai.conditions.index_fields import (
    FIELD,
    FIELDS,
    VECTOR_FIELD,
    VECTOR_PATH,
    VERSION,
    validate_bundle_id,
)
from depositarai.conditions.query import (
    compile_filters,
    map_bounds,
    validate_conditions,
)


@lru_cache(maxsize=32)
def drawn_area(key: str):
    if key.startswith("bbox:"):
        shape = spatial.bbox_shape(map_bounds(key))
    else:
        _, shape = spatial.area_definition(key)
    whole, partial = spatial.township_coverage(shape)
    return shape, whole, partial


def with_inferred_towns(clause: Mapping[str, Any], codes: frozenset[str]):
    if not codes:
        return clause
    inferred = {
        "bool": {
            "filter": [
                {"term": {spatial.PROVENANCE: "inferred_region"}},
                {"terms": {spatial.TOWNSHIPS: sorted(codes)}},
            ]
        }
    }
    return {"bool": {"should": [clause, inferred], "minimum_should_match": 1}}


def _unknown_area(key: str):
    unknown = {"term": {spatial.PROVENANCE: "unknown"}}
    if key.startswith(("bbox:", "radius:")):
        _, whole, partial = drawn_area(key)
        possible = with_inferred_towns(unknown, partial)
        if whole and partial:
            return {
                "bool": {
                    "filter": [possible],
                    "must_not": [
                        {"terms": {spatial.TOWNSHIPS: sorted(whole)}}
                    ],
                }
            }
        return possible
    if spatial.county_selection(key):
        return {
            "bool": {
                "filter": [unknown],
                "must_not": [{"exists": {"field": spatial.INFERRED_COUNTY}}],
            }
        }
    return unknown


def one_of(identifiers: Sequence[str]):
    """Match these datasets. The index names a document by its dataset."""
    return {"ids": {"values": identifiers}}


def _one_of(name: str, values: Sequence[str]):
    if name == "_id":
        return one_of(values)
    return {"terms": {FIELD + "." + name: values}}


def _translate(node: Mapping[str, Any]):
    """Translate only the AST produced locally by compile_filters()."""
    if "conditions" in node:
        children = [_translate(c) for c in node["conditions"]]
        if node["operator"] == "AND":
            return {"bool": {"filter": children}}
        if node["operator"] == "OR":
            return {"bool": {"should": children, "minimum_should_match": 1}}
        raise ValueError("unsupported internal boolean operation")
    name = node["field"].removeprefix("meta.")
    if name not in FIELDS and name != "_id":
        raise ValueError("unsupported internal field")
    field = FIELD + "." + name
    op, value = node["operator"], node["value"]
    if op == "==":
        return {"term": {field: value}}
    if op == "in":
        return _one_of(name, value)
    if op == "not in":
        return {"bool": {"must_not": [_one_of(name, value)]}}
    if op == "not between":
        # One two-sided range matches when any single value lies in it.
        low, high = value
        return {
            "bool": {
                "must_not": [{"range": {field: {"gte": low, "lte": high}}}]
            }
        }
    if op in ("<", "<=", ">", ">="):
        return {
            "range": {
                field: {
                    {"<": "lt", "<=": "lte", ">": "gt", ">=": "gte"}[op]: value
                }
            }
        }
    raise ValueError("unsupported internal comparison")


def condition_filter(
    conditions: Mapping[str, Any],
    *,
    format_keys: Mapping[str, list[str]] | None = None,
    title_periods: Mapping[str, tuple[int, int]] | None = None,
):
    """Leave out the datasets that the time or the files rule out.

    The choices have no filter here. See index.outside_choices for them.
    """
    validate_conditions(conditions)
    if "bbox" in conditions:
        raise ValueError("geographic index filtering not enabled")
    outside = _translate(
        compile_filters(
            conditions, format_keys=format_keys, title_periods=title_periods
        )["outside"]
    )
    # Retain matching and unknown observations; exclude only proven mismatches.
    # A missing/unmigrated projection is an error in the index, NOT an unknown
    # observation date, so those documents must fail closed.
    return {
        "bool": {
            "filter": [{"term": {FIELD + ".schema": VERSION}}],
            "must_not": [outside],
        }
    }


def catalog_filter(bundle_id: str):
    validate_bundle_id(bundle_id)
    return {
        "bool": {
            "filter": [
                {"term": {FIELD + ".catalog": bundle_id}},
                {"term": {"label": CATALOG_LABEL}},
                {"term": {"virtual_host": CATALOG_VIRTUAL_HOST}},
                {"term": {"role": CATALOG_SEARCH_ROLE}},
            ],
            # A role with the prefix "D" denies the access.
            "must_not": [{"term": {"role": "D" + CATALOG_SEARCH_ROLE}}],
        }
    }


def _text_fields(literal: str):
    """Search every field, or only the full text for very many words.

    OpenSearch refuses a search with more than 1,024 words times fields, and
    reads each pair of Chinese characters as a word. The filters need room.
    """
    words = sum(1 if word.isascii() else len(word) for word in literal.split())
    # The full text repeats the words of both other fields.
    if words > 300:
        return ["content"]
    return ["title^2", "content", "important_content^2"]


def _ranked_query(
    branch: str,
    literal: str,
    vector: list[float] | None,
    filt: Mapping[str, Any],
    exact_urls: Sequence[str],
    topic_forms: Sequence[str],
):
    if branch == "exact":
        ranked = {"terms": {"url": list(exact_urls)}}
    elif branch == "topic":
        match = {"fields": ["title^2", "important_content"], "type": "phrase"}
        phrases = [
            {"multi_match": {**match, "query": form}}
            for form in (literal, *topic_forms)
        ]
        ranked = {"bool": {"should": phrases, "minimum_should_match": 1}}
    elif branch == "lexical":
        ranked = {
            "multi_match": {
                "query": literal,
                "fields": _text_fields(literal),
                "type": "best_fields",
                "operator": "or",
            }
        }
    elif branch == "vector":
        if (
            not isinstance(vector, list)
            or len(vector) != DIMENSIONS
            or any(
                type(v) not in (int, float) or not math.isfinite(v)
                for v in vector
            )
            or not any(vector)
        ):
            raise ValueError(
                f"expected a finite nonzero {DIMENSIONS}-dimensional "
                "query vector"
            )
        ranked = {
            "nested": {
                "path": VECTOR_PATH,
                "score_mode": "max",
                "query": {
                    "knn": {
                        VECTOR_FIELD: {
                            "vector": list(vector),
                            "k": 100,
                            "filter": filt,
                        }
                    }
                },
            }
        }
    else:
        raise ValueError("unsupported retrieval branch")
    return ranked


def removal_examples_query(
    bundle_id: str, forms: Sequence[str], candidate_ids: Sequence[str]
):
    """Rank the bounded candidates together, including zero-score matches."""
    return {
        "size": len(candidate_ids),
        "timeout": "10s",
        "track_total_hits": False,
        "query": {
            "bool": {
                "filter": [
                    catalog_filter(bundle_id),
                    condition_filter({}),
                    one_of(candidate_ids),
                ],
                "should": [
                    _ranked_query("topic", forms[0], None, {}, (), forms[1:])
                ],
                "minimum_should_match": 0,
            }
        },
    }


def retrieval_query(
    query: str,
    conditions: Mapping[str, Any],
    bundle_id: str,
    *,
    branch: str,
    top_k: int = MAX_TOP_K,
    vector: list[float] | None = None,
    dataset_filter: Mapping[str, Any] | None = None,
    format_keys: Mapping[str, list[str]] | None = None,
    title_periods: Mapping[str, tuple[int, int]] | None = None,
    area_filter: Mapping[str, Any] | None = None,
    area_scope: Literal["any", "inside", "unknown"] = "any",
    exact_urls: Sequence[str] = (),
    topic_forms: Sequence[str] = (),
):
    """Both lexical and nested ANN paths choose among the SAME datasets.

    The dataset filter leaves out withdrawn datasets and those outside a
    choice, so they never take a candidate slot. A vector query has it only
    inside the kNN filter, and the other filters also around it. In both
    paths, validate_hits refuses a hit that should not be there. BM25 weights
    here are fixed settings shared by every product query.
    """
    if type(top_k) is not int or not 1 <= top_k <= MAX_TOP_K:
        raise ValueError(f"top_k outside 1..{MAX_TOP_K}")
    literal = normalize_query(query)
    filt = {
        "bool": {
            "filter": [
                catalog_filter(bundle_id),
                condition_filter(
                    conditions,
                    format_keys=format_keys,
                    title_periods=title_periods,
                ),
            ]
        }
    }
    if area_scope == "unknown":
        filt["bool"]["filter"].append(
            _unknown_area(conditions.get("place", ""))
        )
    elif area_filter is not None:
        filt["bool"]["filter"].append(
            area_filter
            if area_scope == "inside"
            else {
                "bool": {
                    "should": [
                        area_filter,
                        _unknown_area(conditions.get("place", "")),
                    ],
                    "minimum_should_match": 1,
                }
            }
        )
    chosen = filt
    if dataset_filter is not None:
        chosen = {"bool": {"filter": [filt, dataset_filter]}}
    ranked = _ranked_query(
        branch, literal, vector, chosen, exact_urls, topic_forms
    )
    # The kNN filter has the list, and a second copy costs time.
    outer = filt if branch == "vector" else chosen
    selection: dict[str, Any] = {"filter": [outer], "must": [ranked]}
    # Keep the original hits and reward the order of their title bigrams.
    if (
        branch == "lexical"
        and 3 <= len(literal) <= 6
        and all(HAN.fullmatch(char) for char in literal)
    ):
        selection["should"] = [
            {"match_phrase": {"title": {"query": literal, "boost": 0.2}}}
        ]
        selection["minimum_should_match"] = 0
    return {
        "size": top_k,
        "timeout": "10s",
        "track_total_hits": True,
        "_source": ["dataset_id", "url", "title"],
        "query": {"bool": selection},
    }

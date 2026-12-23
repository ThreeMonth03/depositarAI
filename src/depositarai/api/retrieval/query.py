"""Compile literal searches and validated
conditions into one OpenSearch query.
"""

import math
from copy import deepcopy

from depositarai.catalog import spatial
from depositarai.catalog.embedding import DIMENSIONS
from depositarai.catalog.policy import (
    CATALOG_LABEL,
    CATALOG_SEARCH_ROLE,
    CATALOG_VIRTUAL_HOST,
)
from depositarai.catalog.query import normalize_query
from depositarai.eligibility import DATASET_ID, MAX_DATASETS
from depositarai.planning.conditions import (
    compile_filters,
    validate_conditions,
)
from depositarai.planning.index_filters import (
    FIELD,
    FIELDS,
    VECTOR_FIELD,
    VECTOR_PATH,
    VERSION,
    validate_bundle_id,
)


def _unknown_area(key):
    unknown = {"term": {spatial.PROVENANCE: "unknown"}}
    if spatial.county_selection(key):
        return {
            "bool": {
                "filter": [unknown],
                "must_not": [{"exists": {"field": spatial.INFERRED_COUNTY}}],
            }
        }
    return unknown


def _translate(node):
    """Translate only the AST produced locally by compile_filters()."""
    if "conditions" in node:
        children = [_translate(c) for c in node["conditions"]]
        if node["operator"] == "AND":
            return {"bool": {"filter": children}}
        if node["operator"] == "OR":
            return {"bool": {"should": children, "minimum_should_match": 1}}
        raise ValueError("unsupported internal boolean operation")
    name = node["field"].removeprefix("meta.")
    if name not in FIELDS and name != "url":
        raise ValueError("unsupported internal field")
    field = name if name == "url" else FIELD + "." + name
    op, value = node["operator"], node["value"]
    if op == "==":
        return {"term": {field: value}}
    if op == "in":
        return {"terms": {field: value}}
    if op == "not in":
        return {"bool": {"must_not": [{"terms": {field: value}}]}}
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


def condition_filter(conditions, *, format_urls=None):
    validate_conditions(conditions)
    if "bbox" in conditions:
        raise ValueError("geographic index filtering not enabled")
    outside = _translate(
        compile_filters(conditions, format_urls=format_urls)["outside"]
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


def catalog_filter(bundle_id):
    validate_bundle_id(bundle_id)
    return {
        "bool": {
            "filter": [
                # Fess's *_id dynamic template treats 'id' as Indonesian;
                # the legacy source identifier is NOT an exact keyword field.
                {"term": {FIELD + ".catalog": bundle_id}},
                {"term": {"label": CATALOG_LABEL}},
                {"term": {"virtual_host": CATALOG_VIRTUAL_HOST}},
                {"term": {"role": CATALOG_SEARCH_ROLE}},
            ],
            # Fess 15.8's configured/default denied-role prefix is 'D'. This
            # adapter
            # is limited to the single verified public catalog role, not users'
            # general Fess role expressions.
            "must_not": [{"term": {"role": "D" + CATALOG_SEARCH_ROLE}}],
        }
    }


def withdrawn_filter(urls):
    """Match the datasets with these catalog URLs, for exclusion.

    Catalog verification proves ``url`` is an exact keyword holding each
    sealed URL. Nothing proves that of ``dataset_id``, whose ``_id`` suffix
    matches Fess's Indonesian text template. The withdrawal list's own size
    limit keeps the terms within OpenSearch's ``index.max_terms_count``,
    65,536 by default.
    """
    if (
        type(urls) is not list
        or not 1 <= len(urls) <= MAX_DATASETS
        or any(type(url) is not str or not url for url in urls)
    ):
        raise ValueError("invalid withdrawn dataset URLs")
    return {"terms": {"url": sorted(set(urls))}}


def _ranked_query(branch, literal, vector, filt, exact_urls):
    if branch == "exact":
        ranked = {"terms": {"url": list(exact_urls)}}
    elif branch == "lexical":
        ranked = {
            "multi_match": {
                "query": literal,
                "fields": ["title^2", "content", "important_content^2"],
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
                "expected finite nonzero Granite 768D query vector"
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
                            "filter": deepcopy(filt),
                        }
                    }
                },
            }
        }
    else:
        raise ValueError("unsupported retrieval branch")
    return ranked


def retrieval_query(
    query,
    conditions,
    bundle_id,
    *,
    branch,
    top_k=20,
    vector=None,
    withdrawn_urls=(),
    withdrawn_ids=(),
    format_urls=None,
    area_filter=None,
    in_area_only=False,
    unknown_area_only=False,
    exact_urls=(),
):
    """Both lexical and nested ANN paths enforce the SAME bounded filter.

    The kNN copy is an efficient filter during candidate selection; the outer
    copy remains an independent enforcement boundary. BM25 weights here are
    fixed settings shared by every product query. Withdrawn datasets are
    excluded inside that filter, so they never take a candidate slot.
    """
    if type(top_k) is not int or not 1 <= top_k <= 20:
        raise ValueError("top_k outside 1..20")
    literal = normalize_query(query)
    filt = {
        "bool": {
            "filter": [
                catalog_filter(bundle_id),
                condition_filter(conditions, format_urls=format_urls),
            ]
        }
    }
    if unknown_area_only:
        filt["bool"]["filter"].append(
            _unknown_area(conditions.get("place", ""))
        )
    elif area_filter is not None:
        filt["bool"]["filter"].append(
            area_filter
            if in_area_only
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
    if withdrawn_urls:
        filt["bool"]["must_not"] = [withdrawn_filter(list(withdrawn_urls))]
    if withdrawn_ids:
        # The direct writer uses the dataset UUID as the native document ID.
        if (
            withdrawn_urls
            or len(withdrawn_ids) > MAX_DATASETS
            or any(
                type(key) is not str or not DATASET_ID.fullmatch(key)
                for key in withdrawn_ids
            )
        ):
            raise ValueError("invalid withdrawn dataset IDs")
        filt["bool"]["must_not"] = [
            {"ids": {"values": sorted(set(withdrawn_ids))}}
        ]
    ranked = _ranked_query(branch, literal, vector, filt, exact_urls)
    return {
        "size": top_k,
        "timeout": "10s",
        "track_total_hits": True,
        "_source": ["dataset_id", "url", "title"],
        "query": {"bool": {"filter": [filt], "must": [ranked]}},
    }

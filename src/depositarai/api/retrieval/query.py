"""Compile literal searches and validated
conditions into one OpenSearch query.
"""

import math

from depositarai.catalog import spatial
from depositarai.catalog.embedding import DIMENSIONS
from depositarai.catalog.policy import (
    CATALOG_LABEL,
    CATALOG_SEARCH_ROLE,
    CATALOG_VIRTUAL_HOST,
)
from depositarai.catalog.query import normalize_query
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


# Each of them names one document.
_KEYS = ("_id", "url")


def one_of(field, values):
    """Match the documents that have one of these values."""
    if field == "_id":
        return {"ids": {"values": values}}
    return {"terms": {field: values}}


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
    if name not in FIELDS and name not in _KEYS:
        raise ValueError("unsupported internal field")
    field = name if name in _KEYS else FIELD + "." + name
    op, value = node["operator"], node["value"]
    if op == "==":
        return {"term": {field: value}}
    if op == "in":
        return one_of(field, value)
    if op == "not in":
        return {"bool": {"must_not": [one_of(field, value)]}}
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


def condition_filter(conditions, *, format_keys=None):
    """Leave out the datasets that the time or the files rule out.

    The choices have no filter here. See index.outside_choices for them.
    """
    validate_conditions(conditions)
    if "bbox" in conditions:
        raise ValueError("geographic index filtering not enabled")
    outside = _translate(
        compile_filters(conditions, format_keys=format_keys)["outside"]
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
                            "filter": filt,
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
    dataset_filter=None,
    format_keys=None,
    area_filter=None,
    in_area_only=False,
    unknown_area_only=False,
    exact_urls=(),
):
    """Both lexical and nested ANN paths choose among the SAME datasets.

    The dataset filter leaves out withdrawn datasets and those outside a
    choice, so they never take a candidate slot. A vector query has it only
    inside the kNN filter, and the other filters also around it. In both
    paths, validate_hits refuses a hit that should not be there. BM25 weights
    here are fixed settings shared by every product query.
    """
    if type(top_k) is not int or not 1 <= top_k <= 20:
        raise ValueError("top_k outside 1..20")
    literal = normalize_query(query)
    filt = {
        "bool": {
            "filter": [
                catalog_filter(bundle_id),
                condition_filter(conditions, format_keys=format_keys),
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
    chosen = filt
    if dataset_filter is not None:
        chosen = {"bool": {"filter": [filt, dataset_filter]}}
    ranked = _ranked_query(branch, literal, vector, chosen, exact_urls)
    # The kNN filter has the list, and a second copy costs time.
    outer = filt if branch == "vector" else chosen
    return {
        "size": top_k,
        "timeout": "10s",
        "track_total_hits": True,
        "_source": ["dataset_id", "url", "title"],
        "query": {"bool": {"filter": [outer], "must": [ranked]}},
    }

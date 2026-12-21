"""Conservative metadata predicates; no model or live-index access.

Coarse dates describe uncertain endpoints, not fabricated observation days.
Filters distinguish supported overlap, provable exclusion, and unknown.
Geographic predicates compare declared bboxes, not administrative boundaries.
"""

from __future__ import annotations

import calendar
from collections.abc import Mapping
from datetime import date
import re
from typing import Literal, get_args

from search.catalog.formats import (
    EVIDENCE_SOURCES,
    LINK_KINDS,
    MAX_EXTENSION_PARTS,
    canonical_format,
    extension_format,
    literal_extension,
)

from search.catalog.policy import (
    CATALOG_FIELDS,
    catalog_label,
    effective_languages,
)

TextFormatName = Literal[
    "CSV", "PDF", "XLSX", "ZIP", "JSON", "GEOJSON", "SHP", "JPEG"
]
FormatName = Literal[TextFormatName, "TIFF"]
TEXT_FORMATS: tuple[TextFormatName, ...] = get_args(TextFormatName)
FORMATS: tuple[FormatName, ...] = get_args(FormatName)
MAX_CATALOG_VALUES = 4
MIN_DAY, MAX_DAY = date.min.toordinal(), date.max.toordinal()
_FORMAT_TOKEN = re.compile(r"[A-Z][A-Z0-9]{0,11}")
# Declared values that name a link or nothing, not one concrete file format.
_UNRESOLVED_FORMATS = frozenset(
    {
        *("DATA", "DATALESS", "EXCEL", "EXL", "FILE"),
        *("LINK", "OTHER", "TEXT", "URL"),
    }
)


def _declared_format_token(value: str) -> str:
    token = value.strip().upper().removeprefix(".")
    return canonical_format(value) or token


def _declared(value):
    """Map one CKAN-declared format to (allowed name or None, proves format).

    A declaration proves its resource's format only when it is one clear
    token or a whitelisted alias. Lists, compressed pairs and link markers stay
    unresolved, so they cannot prove that an allowed format is absent.
    """
    if not isinstance(value, str):
        raise ValueError("declared format must be text")
    token = _declared_format_token(value)
    if token == "GEOTIFF":
        token = "TIFF"
    if token in FORMATS:
        return token, True
    proves = bool(_FORMAT_TOKEN.fullmatch(token)) and (
        token not in _UNRESOLVED_FORMATS
    )
    return None, proves


def date_bounds(value):
    """Return ordinal bounds and precision;
    accept unpadded month/day fields.
    """
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9]{4}(?:-[0-9]{1,2}(?:-[0-9]{1,2})?)?", value
    ):
        raise ValueError("unsupported date shape")
    parts = list(map(int, value.split("-")))
    year = parts[0]
    month = parts[1] if len(parts) > 1 else 1
    day = parts[2] if len(parts) > 2 else 1
    low = date(year, month, day)
    if len(parts) == 1:
        high, precision = date(year, 12, 31), "year"
    elif len(parts) == 2:
        high = date(year, month, calendar.monthrange(year, month)[1])
        precision = "month"
    else:
        high, precision = low, "day"
    return low.toordinal(), high.toordinal(), precision


def checked_bbox(value):
    if not isinstance(value, list) or len(value) != 4:
        raise ValueError("bbox must have four coordinates")
    if any(type(v) not in (int, float) or not -180 <= v <= 180 for v in value):
        raise ValueError("bbox requires finite numbers, not booleans")
    west, south, east, north = value
    if not (-180 <= west <= east <= 180 and -90 <= south <= north <= 90):
        raise ValueError("bbox bounds or unsupported antimeridian crossing")
    return tuple(value)


def project(document):
    """Project conservative condition fields for the search index.

    Declared coverage comes first. Only when neither date is declared does
    a period the title names stand in, with ``time_source`` "title"; one
    declared date, or an unreadable one, keeps the title out.
    """
    temporal = document["temporal"]
    result = {"record": True, "time_source": "metadata"}
    result.update(_coverage_fields(temporal["start"], temporal["end"]))
    title = _title_coverage(document)
    if result["time_status"] == "absent" and title is not None:
        result.update(_coverage_fields(title["start"], title["end"]))
        result["time_source"] = "title"
    result["file_years_outside_coverage"] = _years_outside_coverage(
        result, _file_years(document)
    )
    bbox = document["bbox"]
    coordinates = [bbox.get(k) for k in ("x_min", "y_min", "x_max", "y_max")]
    try:
        if bbox["status"] != "complete":
            raise ValueError("bbox incomplete")
        coordinates = checked_bbox(coordinates)
        result["bbox_known"] = True
    except ValueError:
        coordinates = (0, 0, 0, 0)
        result["bbox_known"] = False
    result.update(zip(("west", "south", "east", "north"), coordinates))
    result.update(_project_formats(document))
    for field in CATALOG_FIELDS:
        result[field] = sorted(set(document.get(field, ())))
    result["inferred_language"] = (
        None if result["language"] else document.get("inferred_language")
    )
    result["language_known"] = bool(effective_languages(result))
    return result


def _coverage_fields(first, last):
    """Index fields for one coverage's endpoint texts and its status."""
    result = {}
    invalid = False
    for side, value in (("start", first), ("end", last)):
        known = value not in (None, "")
        try:
            low, high, precision = (
                date_bounds(value) if known else (0, 0, "absent")
            )
        except ValueError:
            low, high, precision, invalid = 0, 0, "invalid", True
            known = False
        result.update(
            {
                side + "_known": known,
                side + "_lo": low,
                side + "_hi": high,
                side + "_precision": precision,
            }
        )
    start, end = result["start_known"], result["end_known"]
    if start and end and result["start_lo"] > result["end_hi"]:
        invalid = True
    result["time_status"] = (
        "invalid"
        if invalid
        else "complete"
        if start and end
        else "partial"
        if start or end
        else "absent"
    )
    return result


def _title_coverage(document):
    """The period the title names, or None; older captures carry none."""
    value = document.get("title_coverage")
    if value is None:
        return None
    if (
        not isinstance(value, Mapping)
        or set(value) != {"start", "end"}
        or _coverage_fields(value["start"], value["end"])["time_status"]
        != "complete"
    ):
        raise ValueError("title coverage must be one ordered period")
    return value


def _file_years(document):
    """Years resource names show; older captures carry none."""
    years = document.get("file_years", ())
    if not isinstance(years, (list, tuple)) or any(
        type(year) is not int for year in years
    ):
        raise ValueError("file years must be a list of integers")
    return years


def _years_outside_coverage(result, years):
    """File-name years outside the projected coverage's years, ascending.

    Such a year cannot prove a match, but the coverage, declared or named
    by the title, cannot prove a mismatch for a query that includes it.
    Without valid coverage the time state is unknown anyway, so no year is
    kept.
    """
    if result["time_status"] not in ("complete", "partial"):
        return []
    first, last = date.min.year, date.max.year
    if result["start_known"]:
        first = date.fromordinal(result["start_lo"]).year
    if result["end_known"]:
        last = date.fromordinal(result["end_hi"]).year
    return sorted({year for year in years if not first <= year <= last})


def _checked_evidence(value):
    """Validate one resource's per-source evidence from a bundle or capture."""
    if (
        not isinstance(value, Mapping)
        or set(value) - {"conflict"} != set(EVIDENCE_SOURCES)
        or ("conflict" in value and value["conflict"] is not True)
    ):
        raise ValueError("resource evidence shape")
    extensions, link = value["extensions"], value["link"]
    if not isinstance(value["declared"], str) or (
        extensions is not None
        and (
            not isinstance(extensions, (list, tuple))
            or len(extensions) > MAX_EXTENSION_PARTS
            or any(literal_extension(v) != v for v in extensions)
        )
    ):
        raise ValueError("resource evidence values")
    content = value["content"]
    if (link is not None and link not in LINK_KINDS) or content not in (
        None,
        "CSV",
        "PDF",
    ):
        raise ValueError("resource evidence values")
    return value


def _resource_evidence(document):
    """Each resource's evidence; older captures carry fewer sources."""
    evidence = document.get("resource_evidence")
    if evidence is not None:
        if not isinstance(evidence, (list, tuple)):
            raise ValueError("resource evidence must be a list")
        return [_checked_evidence(entry) for entry in evidence]
    declared = document.get("resource_declared_formats")
    if declared is None:
        return None
    if not isinstance(declared, (list, tuple)):
        raise ValueError("declared formats must be a list")
    return [
        {"declared": value, "extensions": None, "link": None, "content": None}
        for value in declared
    ]


def _resource_formats(entry):
    """Formats one resource shows by any source, and whether it is resolved.

    A corroborated conflict removes the declaration as positive evidence.
    Container and content evidence remain independent.
    """
    name, proves = _declared(entry["declared"])
    extension = extension_format(entry["extensions"])
    if entry.get("conflict"):
        name = None
    names = {name, extension, entry["content"]} - {None}
    resolved = (
        proves
        or extension is not None
        or entry["link"] is not None
        or entry["content"] is not None
    )
    return names, resolved


def _project_formats(document):
    """Dataset-level format presence, literal extensions and completeness."""
    evidence = _resource_evidence(document)
    if evidence is None:
        # Older captures keep only the merged set: presence, never absence.
        formats = {_declared(f)[0] for f in document["resource_formats"]}
        result = {
            "formats_complete": False,
            "extensions": [],
            "extensions_complete": False,
        }
    else:
        judged = [_resource_formats(entry) for entry in evidence]
        formats = set().union(*(names for names, _ in judged))
        # Absence is provable only when every resource is resolved: one
        # clear format from some source, or a recognized web page.
        result = {
            "formats_complete": bool(judged)
            and all(resolved for _, resolved in judged),
            "extensions": sorted(
                {v for entry in evidence for v in entry["extensions"] or ()}
            ),
            "extensions_complete": bool(evidence)
            and all(
                entry["extensions"] is not None or entry["link"] is not None
                for entry in evidence
            ),
        }
    for name in FORMATS:
        result["format_" + name] = name in formats
    return result


def validate_conditions(conditions):
    """Only a bounded contract, never user/model-supplied filter AST or DSL."""
    if not isinstance(conditions, dict) or set(conditions) - {
        "time",
        "bbox",
        "formats",
        "extensions",
        *CATALOG_FIELDS,
    }:
        raise ValueError("unsupported condition fields")
    result = {}
    if "time" in conditions:
        result["time"] = _checked_time(conditions["time"])
    if "bbox" in conditions:
        result["bbox"] = checked_bbox(conditions["bbox"])
    if "formats" in conditions:
        result["formats"] = _checked_group(conditions["formats"], _format)
    if "extensions" in conditions:
        result["extensions"] = _checked_group(
            conditions["extensions"], _extension
        )
    result.update(
        (field, checked_catalog_group(conditions[field]))
        for field in CATALOG_FIELDS
        if field in conditions
    )
    return result


def checked_catalog_group(value):
    mode, include, exclude = _checked_group(value, catalog_label)
    if mode != "any":
        raise ValueError("catalog groups use any")
    return mode, include, exclude


def _checked_time(value):
    if not isinstance(value, dict) or set(value) != {"start", "end"}:
        raise ValueError("time endpoints required")
    if value["start"] is None and value["end"] is None:
        raise ValueError("empty time condition")
    low = MIN_DAY if value["start"] is None else date_bounds(value["start"])[0]
    high = MAX_DAY if value["end"] is None else date_bounds(value["end"])[1]
    if low > high:
        raise ValueError("reversed query interval")
    return low, high


def _format(value):
    return isinstance(value, str) and value in FORMATS


def _extension(value):
    """Any canonical literal extension: values are never enumerated."""
    try:
        return literal_extension(value) == value
    except ValueError:
        return False


def _group_list(values, valid):
    if (
        not isinstance(values, list)
        or len(values) > MAX_CATALOG_VALUES
        or not all(valid(value) for value in values)
        or len(set(values)) != len(values)
    ):
        raise ValueError("unsupported or unbounded condition alternatives")
    return tuple(values)


def _checked_group(value, valid):
    """Return (mode, include, exclude) for one dataset-level value group."""
    if not isinstance(value, dict) or set(value) != {
        "mode",
        "include",
        "exclude",
    }:
        raise ValueError("condition group shape")
    include = _group_list(value["include"], valid)
    exclude = _group_list(value["exclude"], valid)
    mode = value["mode"]
    if mode not in ("any", "all") or (mode == "all" and not include):
        raise ValueError("condition group quantifier")
    if not include and not exclude:
        raise ValueError("empty condition group")
    if set(include) & set(exclude):
        raise ValueError("value included and excluded")
    return mode, include, exclude


def format_state(meta, name):
    """Three-valued presence of one format in a dataset."""
    if meta["format_" + name]:
        return "present"
    return "absent" if meta["formats_complete"] else "unknown"


def extension_state(meta, value):
    """Three-valued presence of one literal file extension in a dataset."""
    if value in meta["extensions"]:
        return "present"
    return "absent" if meta["extensions_complete"] else "unknown"


def _comparison(field, operator, value):
    return {"field": "meta." + field, "operator": operator, "value": value}


def _logic(operator, *conditions):
    return {"operator": operator, "conditions": list(conditions)}


def _query_years(low, high):
    """Calendar years an ordinal query interval touches, inclusive."""
    return date.fromordinal(low).year, date.fromordinal(high).year


def _time_filters(low, high, *, partial_endpoints=False):
    c, logic = _comparison, _logic
    match = logic(
        "AND",
        c("time_status", "==", "complete"),
        c("start_hi", "<=", high),
        c("end_lo", ">=", low),
    )
    if partial_endpoints:
        endpoints = (
            logic(
                "AND",
                c("time_status", "in", ["complete", "partial"]),
                c(side + "_known", "==", True),
                c(side + "_lo", ">=", low),
                c(side + "_hi", "<=", high),
            )
            for side in ("start", "end")
        )
        match = logic("OR", match, *endpoints)
    outside = logic(
        "AND",
        c("time_status", "in", ["complete", "partial"]),
        # No out-of-coverage file year inside the query's years.
        c(
            "file_years_outside_coverage",
            "not between",
            list(_query_years(low, high)),
        ),
        logic(
            "OR",
            logic(
                "AND", c("start_known", "==", True), c("start_lo", ">", high)
            ),
            logic("AND", c("end_known", "==", True), c("end_hi", "<", low)),
        ),
    )
    return [match], [outside]


def _bbox_filters(box):
    c, logic = _comparison, _logic
    west, south, east, north = box
    match = logic(
        "AND",
        c("bbox_known", "==", True),
        c("west", "<=", east),
        c("east", ">=", west),
        c("south", "<=", north),
        c("north", ">=", south),
    )
    outside = logic(
        "AND",
        c("bbox_known", "==", True),
        logic(
            "OR",
            c("west", ">", east),
            c("east", "<", west),
            c("south", ">", north),
            c("north", "<", south),
        ),
    )
    return [match], [outside]


def _format_terms(name):
    present = _comparison("format_" + name, "==", True)
    absent = _logic(
        "AND",
        _comparison("formats_complete", "==", True),
        _comparison("format_" + name, "==", False),
    )
    return present, absent


def _extension_terms(value):
    # Exact keyword terms on one fixed field; the value is never parsed.
    present = _comparison("extensions", "in", [value])
    absent = _logic(
        "AND",
        _comparison("extensions_complete", "==", True),
        _comparison("extensions", "not in", [value]),
    )
    return present, absent


def _group_filters(terms, mode, include, exclude):
    matches, exclusions = [], []
    if include:
        present, absent = zip(*map(terms, include))
        # any: one present matches, all absent excludes; all is the dual.
        inner, outer = ("OR", "AND") if mode == "any" else ("AND", "OR")
        matches.append(_logic(inner, *present))
        exclusions.append(_logic(outer, *absent))
    if exclude:
        present, absent = zip(*map(terms, exclude))
        matches.append(_logic("AND", *absent))
        exclusions.append(_logic("OR", *present))
    return matches, exclusions


def _catalog_filters(field, include, exclude):
    if field == "language":
        return _group_filters(_language_terms, "any", include, exclude)
    # An absent field is an empty catalog value set. An inclusion must
    # have evidence, and an exclusion only removes an exact match.
    matches, outside = [], []
    if include:
        matches.append(_comparison(field, "in", list(include)))
        outside.append(_comparison(field, "not in", list(include)))
    if exclude:
        matches.append(_comparison(field, "not in", list(exclude)))
        outside.append(_comparison(field, "in", list(exclude)))
    return matches, outside


def _language_terms(value):
    c = _comparison
    fields = ("language", "inferred_language")
    return (
        _logic("OR", *(c(field, "in", [value]) for field in fields)),
        _logic(
            "AND",
            c("language_known", "==", True),
            *(c(field, "not in", [value]) for field in fields),
        ),
    )


def _catalog_state(meta, field, include, exclude):
    if field == "language":
        values = effective_languages(meta)
        if not values:
            return "unknown"
    else:
        values = meta.get(field, ())
    values = set(values)
    failed = (include and values.isdisjoint(include)) or not values.isdisjoint(
        exclude
    )
    return "outside" if failed else "match"


def compile_filters(conditions):
    """Produce disjoint match/outside filters; unknown is their complement."""
    return _compile_filters(validate_conditions(conditions), _format_terms)


def _compile_filters(query, format_terms, *, partial_endpoints=False):
    parts = []
    if "time" in query:
        parts.append(
            _time_filters(*query["time"], partial_endpoints=partial_endpoints)
        )
    if "bbox" in query:
        parts.append(_bbox_filters(query["bbox"]))
    if "formats" in query:
        parts.append(_group_filters(format_terms, *query["formats"]))
    if "extensions" in query:
        parts.append(_group_filters(_extension_terms, *query["extensions"]))
    parts.extend(
        _catalog_filters(field, *query[field][1:])
        for field in CATALOG_FIELDS
        if field in query
    )
    matches = [node for match, _ in parts for node in match]
    exclusions = [node for _, outside in parts for node in outside]
    c, logic = _comparison, _logic
    return {
        "match": logic("AND", *matches)
        if matches
        else c("record", "==", True),
        "outside": logic("OR", *exclusions)
        if exclusions
        else c("record", "==", False),
    }


def combine(states):
    """Three-valued AND: any outside wins, then any unknown, else match."""
    states = tuple(states)
    if "outside" in states:
        return "outside"
    return "unknown" if "unknown" in states else "match"


def _time_state(meta, low, high, *, partial_endpoints=False):
    if meta["time_status"] not in ("complete", "partial"):
        return "unknown"
    if (meta["start_known"] and meta["start_lo"] > high) or (
        meta["end_known"] and meta["end_hi"] < low
    ):
        # A file-name year in the query withholds the mismatch; file-name
        # years never create a match.
        first, last = _query_years(low, high)
        years = meta["file_years_outside_coverage"]
        if any(first <= year <= last for year in years):
            return "unknown"
        return "outside"
    if (
        meta["time_status"] == "complete"
        and meta["start_hi"] <= high
        and meta["end_lo"] >= low
    ):
        return "match"
    # An endpoint entirely within the query proves overlap even when the
    # other endpoint is unknown.
    if partial_endpoints and any(
        meta[side + "_known"]
        and low <= meta[side + "_lo"]
        and meta[side + "_hi"] <= high
        for side in ("start", "end")
    ):
        return "match"
    return "unknown"


def _bbox_state(meta, box):
    west, south, east, north = box
    if not meta["bbox_known"]:
        return "unknown"
    if (
        meta["west"] > east
        or meta["east"] < west
        or meta["south"] > north
        or meta["north"] < south
    ):
        return "outside"
    return "match"


def _group_state(state_of, mode, include, exclude):
    """One group's state; NOT unknown stays unknown."""
    states = []
    if include:
        found = [state_of(value) for value in include]
        satisfied, refuted = (any, all) if mode == "any" else (all, any)
        if satisfied(f == "present" for f in found):
            states.append("match")
        elif refuted(f == "absent" for f in found):
            states.append("outside")
        else:
            states.append("unknown")
    if exclude:
        found = [state_of(value) for value in exclude]
        if "present" in found:
            states.append("outside")
        elif all(f == "absent" for f in found):
            states.append("match")
        else:
            states.append("unknown")
    return combine(states)


def classify_parts(meta, conditions):
    """Per-condition states: imperative, independent of the filter AST."""
    return _classify_parts(
        meta,
        validate_conditions(conditions),
        lambda name: format_state(meta, name),
    )


def _classify_parts(meta, query, format_of, *, partial_endpoints=False):
    parts = {}
    if "time" in query:
        parts["time"] = _time_state(
            meta, *query["time"], partial_endpoints=partial_endpoints
        )
    if "bbox" in query:
        parts["bbox"] = _bbox_state(meta, query["bbox"])
    if "formats" in query:
        parts["formats"] = _group_state(format_of, *query["formats"])
    if "extensions" in query:
        parts["extensions"] = _group_state(
            lambda value: extension_state(meta, value), *query["extensions"]
        )
    parts.update(
        (field, _catalog_state(meta, field, *query[field][1:]))
        for field in CATALOG_FIELDS
        if field in query
    )
    return parts


def classify(meta, conditions):
    """Reference dataset state for all conditions combined."""
    return combine(classify_parts(meta, conditions).values())

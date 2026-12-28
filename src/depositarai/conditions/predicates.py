"""Conservative metadata predicates; no model or live-index access.

Coarse dates describe uncertain endpoints, not fabricated observation days.
Geographic predicates compare declared bboxes, not administrative boundaries.

Filter that fires    Classifier    Search
match                match         keep
outside              outside       exclude
neither              unknown       keep

A CSV and a file of unknown format prove "CSV" but leave "no ZIP" unknown.
"""

from __future__ import annotations

import calendar
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import date
from typing import Any, Literal, get_args

from depositarai.catalog.choices import CATALOG_FIELDS, CHOICES, Choice
from depositarai.catalog.formats import (
    EVIDENCE_SOURCES,
    LINK_KINDS,
    MAX_EXTENSION_PARTS,
    canonical_format,
    extension_format,
    literal_extension,
)
from depositarai.catalog.policy import catalog_label

FormatName = Literal[
    "CSV", "PDF", "XLSX", "ZIP", "JSON", "GEOJSON", "SHP", "JPEG", "TIFF"
]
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


def _declared(value: str) -> tuple[set[str], bool]:
    """Map a CKAN declaration to (format names, proves format).

    A declaration proves its resource's format only when it is one clear
    token or a whitelisted alias. Lists, compressed pairs and link markers stay
    unresolved, so they cannot prove that an allowed format is absent.
    """
    if not isinstance(value, str):
        raise ValueError("declared format must be text")
    canonical = canonical_format(value)
    token = canonical or value.strip().upper().removeprefix(".")
    proves = bool(_FORMAT_TOKEN.fullmatch(token)) and (
        token not in _UNRESOLVED_FORMATS
    )
    if token == "GEOTIFF":
        return {"GEOTIFF", "TIFF"}, True
    return ({token} if canonical or proves else set()), proves


def date_bounds(value: str | None):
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


def checked_bbox(value: Any):
    if not isinstance(value, list) or len(value) != 4:
        raise ValueError("bbox must have four coordinates")
    if any(type(v) not in (int, float) or not -180 <= v <= 180 for v in value):
        raise ValueError("bbox requires finite numbers, not booleans")
    west, south, east, north = value
    if not (-180 <= west <= east <= 180 and -90 <= south <= north <= 90):
        raise ValueError("bbox bounds or unsupported antimeridian crossing")
    return tuple(value)


def project_time(document: Mapping[str, Any]):
    """Project the period shared by the index and the displayed coverage.

    Declared coverage comes first. Only when neither date is declared does
    a period the title names stand in, with ``time_source`` "title"; one
    declared date, or an unreadable one, keeps the title out.
    """
    temporal = document["temporal"]
    result = {"time_source": "metadata"}
    result.update(_coverage_fields(temporal["start"], temporal["end"]))
    title = _title_coverage(document)
    if result["time_status"] == "absent" and title is not None:
        result.update(_coverage_fields(title["start"], title["end"]))
        result["time_source"] = "title"
    return result


def condition_fields(document: Mapping[str, Any]):
    """Return the conservative condition fields of a dataset for the index."""
    result = {"record": True, **project_time(document)}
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
    for choice in CHOICES:
        values = sorted(set(document.get(choice.name, ())))
        result[choice.name] = values
        if choice.derived:
            result[choice.derived] = (
                None if values else document.get(choice.derived)
            )
        if choice.unknown_if_missing:
            result[choice.name + "_known"] = bool(choice.values(result))
    return result


def _coverage_fields(first: str | None, last: str | None):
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


def _title_coverage(document: Mapping[str, Any]):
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


def _file_years(document: Mapping[str, Any]):
    """Years resource names show; older captures carry none."""
    years = document.get("file_years", ())
    if not isinstance(years, (list, tuple)) or any(
        type(year) is not int for year in years
    ):
        raise ValueError("file years must be a list of integers")
    return years


def _years_outside_coverage(result: Mapping[str, Any], years: Sequence[int]):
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


def _checked_evidence(value: Any):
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


def _resource_evidence(document: Mapping[str, Any]):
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


def resource_formats(entry: Mapping[str, Any]):
    """Formats one resource shows by any source, and whether it is resolved.

    A corroborated conflict removes the declaration as positive evidence.
    Container and content evidence remain independent.
    """
    names, proves = _declared(entry["declared"])
    extension = extension_format(entry["extensions"])
    if entry.get("conflict"):
        names.clear()
    names.update({extension, entry["content"]} - {None})
    resolved = (
        proves
        or extension is not None
        or entry["link"] is not None
        or entry["content"] is not None
    )
    return names, resolved


def _project_formats(document: Mapping[str, Any]):
    """Dataset-level format presence, literal extensions and completeness."""
    evidence = _resource_evidence(document)
    if evidence is None:
        # Older captures keep only the merged set: presence, never absence.
        formats = {
            name
            for value in document["resource_formats"]
            for name in _declared(value)[0]
        }
        result = {
            "formats_complete": False,
            "extensions": [],
            "extensions_complete": False,
        }
    else:
        judged = [resource_formats(entry) for entry in evidence]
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


def validate_conditions(conditions: Any):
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


def checked_catalog_group(value: Any):
    mode, include, exclude = _checked_group(value, catalog_label)
    if mode != "any":
        raise ValueError("catalog groups use any")
    return mode, include, exclude


def _checked_time(value: Any):
    if not isinstance(value, dict) or set(value) != {"start", "end"}:
        raise ValueError("time endpoints required")
    if value["start"] is None and value["end"] is None:
        raise ValueError("empty time condition")
    low = MIN_DAY if value["start"] is None else date_bounds(value["start"])[0]
    high = MAX_DAY if value["end"] is None else date_bounds(value["end"])[1]
    if low > high:
        raise ValueError("reversed query interval")
    return low, high


def _format(value: Any):
    return isinstance(value, str) and value in FORMATS


def _extension(value: Any):
    """Any canonical literal extension: values are never enumerated."""
    try:
        return literal_extension(value) == value
    except ValueError:
        return False


def _group_list(values: Any, valid: Callable[[Any], bool]):
    if (
        not isinstance(values, list)
        or len(values) > MAX_CATALOG_VALUES
        or not all(valid(value) for value in values)
        or len(set(values)) != len(values)
    ):
        raise ValueError("unsupported or unbounded condition alternatives")
    return tuple(values)


def _checked_group(value: Any, valid: Callable[[Any], bool]):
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


def format_state(meta: Mapping[str, Any], name: str):
    """Three-valued presence of one format in a dataset."""
    if meta["format_" + name]:
        return "present"
    return "absent" if meta["formats_complete"] else "unknown"


def extension_state(meta: Mapping[str, Any], value: str):
    """Three-valued presence of one literal file extension in a dataset."""
    if value in meta["extensions"]:
        return "present"
    return "absent" if meta["extensions_complete"] else "unknown"


def _comparison(
    field: str,
    operator: str,
    value: str | float | Sequence[str] | Sequence[int],
):
    return {"field": "meta." + field, "operator": operator, "value": value}


def _logic(operator: str, *conditions: Mapping[str, Any]):
    return {"operator": operator, "conditions": list(conditions)}


def query_years(low: int, high: int):
    """Calendar years an ordinal query interval touches, inclusive."""
    return date.fromordinal(low).year, date.fromordinal(high).year


def queried_file_years(
    meta: Mapping[str, Any], interval: tuple[int, int]
) -> list[int]:
    """Return the out-of-coverage file years touched by the query."""
    first, last = query_years(*interval)
    return [
        year
        for year in meta["file_years_outside_coverage"]
        if first <= year <= last
    ]


def _time_filters(low: int, high: int):
    c, logic = _comparison, _logic
    # A start somewhere in 2022 can fall after June, so June is uncertain.
    # A June start proves overlap even without an end.
    # A 2021 start and a 2023 end also prove it.
    # Use the latest possible start and earliest possible end to rule out
    # a gap between the dataset and the query.
    overlap = logic(
        "AND",
        c("time_status", "==", "complete"),
        c("start_hi", "<=", high),
        c("end_lo", ">=", low),
    )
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
    match = logic("OR", overlap, *endpoints)
    outside = logic(
        "AND",
        c("time_status", "in", ["complete", "partial"]),
        # No out-of-coverage file year inside the query's years.
        c(
            "file_years_outside_coverage",
            "not between",
            list(query_years(low, high)),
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


def _bbox_filters(box: tuple[float, ...]):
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


def _format_terms(name: str):
    present = _comparison("format_" + name, "==", True)
    absent = _logic(
        "AND",
        _comparison("formats_complete", "==", True),
        _comparison("format_" + name, "==", False),
    )
    return present, absent


def _extension_terms(value: str):
    # Exact keyword terms on one fixed field; the value is never parsed.
    present = _comparison("extensions", "in", [value])
    absent = _logic(
        "AND",
        _comparison("extensions_complete", "==", True),
        _comparison("extensions", "not in", [value]),
    )
    return present, absent


_FormatTerms = Callable[[str], tuple[Mapping[str, Any], Mapping[str, Any]]]


def _group_filters(
    terms: _FormatTerms,
    mode: str,
    include: Sequence[str],
    exclude: Sequence[str],
):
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


def choice_state(
    choice: Choice,
    values: Sequence[str],
    group: tuple[str, tuple[str, ...], tuple[str, ...]],
):
    missing = choice.unknown_if_missing and not values
    absent = "unknown" if missing else "absent"
    return _group_state(
        lambda value: "present" if value in values else absent, *group
    )


def _compile_filters(
    query: Mapping[str, Any],
    format_terms: _FormatTerms,
):
    parts = []
    if "time" in query:
        parts.append(_time_filters(*query["time"]))
    if "bbox" in query:
        parts.append(_bbox_filters(query["bbox"]))
    if "formats" in query:
        parts.append(_group_filters(format_terms, *query["formats"]))
    if "extensions" in query:
        parts.append(_group_filters(_extension_terms, *query["extensions"]))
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


def combine(states: Iterable[str]):
    """Three-valued AND: any outside wins, then any unknown, else match."""
    states = tuple(states)
    if "outside" in states:
        return "outside"
    return "unknown" if "unknown" in states else "match"


def time_relation(coverage: Mapping[str, Any], asked: Mapping[str, Any]):
    """Describe a confirmed overlap using the bounds of each endpoint."""
    if (
        coverage["status"] != "complete"
        or coverage.get("source") == "title"
        or not asked["start"]
        or not asked["end"]
    ):
        return None
    low, high = _checked_time(dict(asked))
    bounds = _coverage_fields(coverage["start"], coverage["end"])
    if bounds["start_hi"] <= low and bounds["end_lo"] >= high:
        return "covers"
    if bounds["start_lo"] >= low and bounds["end_hi"] <= high:
        return "inside"
    # A coarse endpoint on the boundary can leave containment uncertain.
    if (bounds["start_hi"] < low and bounds["end_hi"] < high) or (
        bounds["start_lo"] > low and bounds["end_lo"] > high
    ):
        return "partial"
    return None


def _time_state(meta: Mapping[str, Any], low: int, high: int):
    if meta["time_status"] not in ("complete", "partial"):
        return "unknown"
    if (meta["start_known"] and meta["start_lo"] > high) or (
        meta["end_known"] and meta["end_hi"] < low
    ):
        # A file-name year in the query withholds the mismatch; file-name
        # years never create a match.
        if queried_file_years(meta, (low, high)):
            return "unknown"
        return "outside"
    if (
        meta["time_status"] == "complete"
        and meta["start_hi"] <= high
        and meta["end_lo"] >= low
    ):
        return "match"
    if any(
        meta[side + "_known"]
        and low <= meta[side + "_lo"]
        and meta[side + "_hi"] <= high
        for side in ("start", "end")
    ):
        return "match"
    return "unknown"


def _bbox_state(meta: Mapping[str, Any], box: tuple[float, ...]):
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


def _group_state(
    state_of: Callable[[str], str],
    mode: str,
    include: Sequence[str],
    exclude: Sequence[str],
):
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


def _classify_parts(
    meta: Mapping[str, Any],
    query: Mapping[str, Any],
    format_of: Callable[[str], str],
):
    parts = {}
    if "time" in query:
        parts["time"] = _time_state(meta, *query["time"])
    if "bbox" in query:
        parts["bbox"] = _bbox_state(meta, query["bbox"])
    if "formats" in query:
        parts["formats"] = _group_state(format_of, *query["formats"])
    if "extensions" in query:
        parts["extensions"] = _group_state(
            lambda value: extension_state(meta, value), *query["extensions"]
        )
    parts.update(
        (
            choice.name,
            choice_state(choice, choice.values(meta), query[choice.name]),
        )
        for choice in CHOICES
        if choice.name in query
    )
    return parts

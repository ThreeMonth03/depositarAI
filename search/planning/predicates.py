"""Conservative metadata predicates; no model or live-index access.

Coarse dates describe uncertain endpoints, not fabricated observation days.
Filters distinguish supported overlap, provable exclusion, and unknown.
Geographic predicates compare declared bboxes, not administrative boundaries.
"""

from __future__ import annotations

import calendar
from datetime import date
import re
from typing import Literal, get_args

FormatName = Literal[
    "CSV", "PDF", "XLSX", "ZIP", "JSON", "GEOJSON", "SHP", "JPEG"
]
FORMATS: tuple[FormatName, ...] = get_args(FormatName)
MIN_DAY, MAX_DAY = date.min.toordinal(), date.max.toordinal()
_FORMAT_ALIASES = {"JPG": "JPEG", "SHAPEFILE": "SHP"}
_FORMAT_TOKEN = re.compile(r"[A-Z][A-Z0-9]{0,11}")
# Declared values that name a link or nothing, not one concrete file format.
_UNRESOLVED_FORMATS = frozenset(
    {
        *("DATA", "DATALESS", "EXCEL", "EXL", "FILE"),
        *("LINK", "OTHER", "TEXT", "URL"),
    }
)


def _declared(value):
    """Map one CKAN-declared format to (allowed name or None, proves format).

    A declaration proves its resource's format only when it is one clear
    token. Lists, MIME types, compressed pairs (CSV.GZ) and link markers stay
    unresolved, so they cannot prove that an allowed format is absent.
    """
    if not isinstance(value, str):
        raise ValueError("declared format must be text")
    token = value.strip().upper().removeprefix(".")
    token = _FORMAT_ALIASES.get(token, token)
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
    """Flat research metadata for Haystack; never writes back to the corpus."""
    temporal = document["temporal"]
    result = {"record": True}
    invalid = False
    for side in ("start", "end"):
        value = temporal[side]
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
    declared = document.get("resource_declared_formats")
    if declared is None:
        # Older captures keep only the merged set: presence, never absence.
        formats = {_declared(f)[0] for f in document["resource_formats"]}
        result["formats_complete"] = False
    else:
        if not isinstance(declared, (list, tuple)):
            raise ValueError("declared formats must be a list")
        parsed = [_declared(f) for f in declared]
        formats = {name for name, _ in parsed}
        # Absence is provable only when every resource names one clear format.
        result["formats_complete"] = bool(parsed) and all(
            proves for _, proves in parsed
        )
    for name in FORMATS:
        result["format_" + name] = name in formats
    return result


def validate_conditions(conditions):
    """Only a bounded contract, never user/model-supplied filter AST or DSL."""
    if not isinstance(conditions, dict) or set(conditions) - {
        "time",
        "bbox",
        "formats",
    }:
        raise ValueError("unsupported condition fields")
    result = {}
    if "time" in conditions:
        value = conditions["time"]
        if not isinstance(value, dict) or set(value) != {"start", "end"}:
            raise ValueError("time endpoints required")
        if value["start"] is None and value["end"] is None:
            raise ValueError("empty time condition")
        low = (
            MIN_DAY
            if value["start"] is None
            else date_bounds(value["start"])[0]
        )
        high = (
            MAX_DAY if value["end"] is None else date_bounds(value["end"])[1]
        )
        if low > high:
            raise ValueError("reversed query interval")
        result["time"] = (low, high)
    if "bbox" in conditions:
        result["bbox"] = checked_bbox(conditions["bbox"])
    if "formats" in conditions:
        result["formats"] = _checked_formats(conditions["formats"])
    return result


def _format_list(values, *, allow_empty):
    if (
        not isinstance(values, list)
        or len(values) > 4
        or (not values and not allow_empty)
        or any(not isinstance(f, str) or f not in FORMATS for f in values)
        or len(set(values)) != len(values)
    ):
        raise ValueError("unsupported or unbounded format alternatives")
    return tuple(values)


def _checked_formats(value):
    """Return (mode, include, exclude) for one dataset-level format group."""
    if not isinstance(value, dict) or set(value) != {
        "mode",
        "include",
        "exclude",
    }:
        raise ValueError("format condition shape")
    include = _format_list(value["include"], allow_empty=True)
    exclude = _format_list(value["exclude"], allow_empty=True)
    mode = value["mode"]
    if mode not in ("any", "all") or (mode == "all" and not include):
        raise ValueError("format quantifier")
    if not include and not exclude:
        raise ValueError("empty format condition")
    if set(include) & set(exclude):
        raise ValueError("format included and excluded")
    return mode, include, exclude


def format_state(meta, name):
    """Three-valued presence of one declared format in a dataset."""
    if meta["format_" + name]:
        return "present"
    return "absent" if meta["formats_complete"] else "unknown"


def _comparison(field, operator, value):
    return {"field": "meta." + field, "operator": operator, "value": value}


def _logic(operator, *conditions):
    return {"operator": operator, "conditions": list(conditions)}


def compile_filters(conditions):
    """Produce disjoint match/outside filters; unknown is their complement."""
    query = validate_conditions(conditions)
    matches, exclusions = [], []
    c, logic = _comparison, _logic
    if "time" in query:
        low, high = query["time"]
        matches.append(
            logic(
                "AND",
                c("time_status", "==", "complete"),
                c("start_hi", "<=", high),
                c("end_lo", ">=", low),
            )
        )
        exclusions.append(
            logic(
                "AND",
                c("time_status", "in", ["complete", "partial"]),
                logic(
                    "OR",
                    logic(
                        "AND",
                        c("start_known", "==", True),
                        c("start_lo", ">", high),
                    ),
                    logic(
                        "AND",
                        c("end_known", "==", True),
                        c("end_hi", "<", low),
                    ),
                ),
            )
        )
    if "bbox" in query:
        west, south, east, north = query["bbox"]
        matches.append(
            logic(
                "AND",
                c("bbox_known", "==", True),
                c("west", "<=", east),
                c("east", ">=", west),
                c("south", "<=", north),
                c("north", ">=", south),
            )
        )
        exclusions.append(
            logic(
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
        )
    if "formats" in query:
        mode, include, exclude = query["formats"]

        def present(name):
            return c("format_" + name, "==", True)

        def absent(name):
            return logic(
                "AND",
                c("formats_complete", "==", True),
                c("format_" + name, "==", False),
            )

        if include:
            # any: one present matches, all absent excludes; all is the dual.
            inner, outer = ("OR", "AND") if mode == "any" else ("AND", "OR")
            matches.append(logic(inner, *map(present, include)))
            exclusions.append(logic(outer, *map(absent, include)))
        if exclude:
            matches.append(logic("AND", *map(absent, exclude)))
            exclusions.append(logic("OR", *map(present, exclude)))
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


def _time_state(meta, low, high):
    if meta["time_status"] not in ("complete", "partial"):
        return "unknown"
    if (meta["start_known"] and meta["start_lo"] > high) or (
        meta["end_known"] and meta["end_hi"] < low
    ):
        return "outside"
    if (
        meta["time_status"] == "complete"
        and meta["start_hi"] <= high
        and meta["end_lo"] >= low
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


def _formats_state(meta, mode, include, exclude):
    states = []
    if include:
        found = [format_state(meta, f) for f in include]
        satisfied, refuted = (any, all) if mode == "any" else (all, any)
        if satisfied(f == "present" for f in found):
            states.append("match")
        elif refuted(f == "absent" for f in found):
            states.append("outside")
        else:
            states.append("unknown")
    if exclude:
        found = [format_state(meta, f) for f in exclude]
        if "present" in found:
            states.append("outside")
        elif all(f == "absent" for f in found):
            states.append("match")
        else:
            states.append("unknown")
    return combine(states)


def classify_parts(meta, conditions):
    """Per-condition states: imperative, independent of the filter AST."""
    query = validate_conditions(conditions)
    parts = {}
    if "time" in query:
        parts["time"] = _time_state(meta, *query["time"])
    if "bbox" in query:
        parts["bbox"] = _bbox_state(meta, query["bbox"])
    if "formats" in query:
        parts["formats"] = _formats_state(meta, *query["formats"])
    return parts


def classify(meta, conditions):
    """Reference dataset state for all conditions combined."""
    return combine(classify_parts(meta, conditions).values())

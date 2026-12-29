"""Query-time condition states and index filters over projected metadata.

Query rules admit verified supplemental formats and count a known endpoint
within the requested period as evidence of overlap.
"""

import re
from collections.abc import Collection, Mapping
from functools import partial
from typing import Any, Literal, get_args

from depositarai.catalog.choices import CATALOG_FIELDS
from depositarai.catalog.names import one_of, read_names, word_key
from depositarai.conditions.predicates import FORMATS as INDEX_FORMATS
from depositarai.conditions.predicates import FormatName as IndexFormatName
from depositarai.conditions.predicates import (
    _checked_group,
    _checked_time,
    _classify_parts,
    _comparison,
    _compile_filters,
    _declared,
    _extension,
    _format_terms,
    _logic,
    checked_catalog_group,
    format_state,
    resource_formats,
)

# The texts of a record in which a missing entry can stand.
RecordText = Literal[
    "title",
    "notes",
    "remarks",
    "process",
    "keywords",
    "file_name",
    "file_description",
    "file_text",
]
# Format names supported by the query-time capability over v8 indexes.
# These are concrete formats declared in the verified catalog, including
# registered media types. This vocabulary also drives planner and UI options.
AddedFormatName = Literal[
    "7Z",
    "ASC",
    "AVI",
    "CPG",
    "DOC",
    "DOCX",
    "GEOTIFF",
    "GIF",
    "GML",
    "GPKG",
    "GPX",
    "GZ",
    "HEIC",
    "HTML",
    "IPYNB",
    "JGW",
    "KML",
    "KMZ",
    "MAT",
    "MD",
    "MP3",
    "MP4",
    "NC",
    "ODP",
    "ODS",
    "ODT",
    "PNG",
    "PPT",
    "PPTX",
    "PRJ",
    "QGZ",
    "RAR",
    "RMD",
    "RTF",
    "SAV",
    "SBN",
    "SBX",
    "SHX",
    "SVG",
    "TAR",
    "TSV",
    "TXT",
    "WAV",
    "XLS",
    "XML",
    "YAML",
]
FormatName = Literal[IndexFormatName, AddedFormatName]
ADDED_FORMATS = get_args(AddedFormatName)
FORMATS: tuple[FormatName, ...] = (*INDEX_FORMATS, *ADDED_FORMATS)

_ADDED = frozenset(ADDED_FORMATS)


MAX_BOX_DEGREES = 10
_BOX_COORD = r"-?[0-9]{1,3}\.[0-9]{7}"
MAP_AREA = (
    r"(?:county:[0-9]{5}(?:[0-9]{3})?"
    rf"|bbox:{_BOX_COORD}(?:,{_BOX_COORD}){{3}})"
)
_SIMPLIFIED_REGION = str.maketrans("灣東離島兩縣馬區", "湾东离岛两县马区")


def _region_key(word: str):
    return (
        word_key(word)
        .replace(" ", "")
        .replace("臺", "台")
        .translate(_SIMPLIFIED_REGION)
    )


REGION_NAMES = read_names(
    "region",
    {
        "北部",
        "中部",
        "南部",
        "東部",
        "離島",
        "西部",
        "東北部",
        "西北部",
        "東南部",
        "西南部",
        "中南部",
    },
    "names",
    "direction",
    "island",
    key=_region_key,
)
REGION_ALIASES = {
    spelling: region
    for name, (region,) in REGION_NAMES["names"].items()
    for form in (name, name.replace("臺", "台"))
    for spelling in (form, form.translate(_SIMPLIFIED_REGION))
}
_REGION_NAME_SUFFIX = (
    r"(?:科技)?大[學学]|研究[會会]|科[學学][園园][區区]|[縱纵]谷"
)
# 花東 is also the end of 宜花東.
_EAST = {name for name in REGION_ALIASES if name.startswith(("花東", "花东"))}
CHINESE_REGIONS = (
    rf"(?:(?<!宜){one_of(_EAST)}|{one_of(REGION_ALIASES.keys() - _EAST)})"
    rf"(?!{_REGION_NAME_SUFFIX})(?:地[區区])?"
)

PLACE_KEY = (
    r"^(?:region:(?:北部|中部|南部|東部|離島)"
    r"|(?:near|prefer):[0-9]{5}(?:[0-9]{3})?"
    r"|county:[0-9]{8}"
    r"|radius:[0-9]{1,3}\.[0-9]{7},[0-9]{1,2}\.[0-9]{7},"
    rf"[0-9]{{1,3}}\.[0-9]{{6}}|{MAP_AREA})$"
)


def is_area_preference(key: str | None):
    return key is not None and key.startswith("prefer:")


def is_drawn_area(key: str):
    """Tell a box or a circle from an area made of townships."""
    return key.startswith(("bbox:", "radius:"))


def is_map_area(key: str | None):
    return key is not None and re.fullmatch(MAP_AREA, key) is not None


def map_bounds(key: str):
    west, south, east, north = map(float, key.removeprefix("bbox:").split(","))
    if not (-180 <= west <= east <= 180 and -90 <= south <= north <= 90):
        raise ValueError("bbox bounds or unsupported antimeridian crossing")
    if not (
        0 < round(east - west, 7) <= MAX_BOX_DEGREES
        and 0 < round(north - south, 7) <= MAX_BOX_DEGREES
    ):
        raise ValueError("map box side length outside bounds")
    return west, south, east, north


def checked_map_area(key: str):
    if not re.fullmatch(MAP_AREA, key):
        raise ValueError("invalid map area")
    if key.startswith("bbox:"):
        bounds = map_bounds(key)
        values = (0.0 if value == 0 else value for value in bounds)
        return "bbox:" + ",".join(f"{value:.7f}" for value in values)

    from depositarai.catalog.spatial import areas

    if key.removeprefix("county:") not in areas():
        raise ValueError("unknown administrative area")
    return key


def validate_conditions(conditions: Any):
    if not isinstance(conditions, dict) or set(conditions) - {
        "time",
        "place",
        "formats",
        "extensions",
        *CATALOG_FIELDS,
    }:
        raise ValueError("unsupported condition fields")
    result = {}
    if "place" in conditions:
        place = conditions["place"]
        if (
            not isinstance(place, str)
            or not re.fullmatch(PLACE_KEY, place)
            or is_area_preference(place)
        ):
            raise ValueError("invalid place condition")
        result["place"] = (
            checked_map_area(place) if is_map_area(place) else place
        )
    if "time" in conditions:
        result["time"] = _checked_time(conditions["time"])
    if "formats" in conditions:
        result["formats"] = _checked_group(
            conditions["formats"],
            lambda value: isinstance(value, str) and value in FORMATS,
        )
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


def supplemental_formats(document: Mapping[str, Any]):
    """Read supplemental formats from verified per-resource evidence."""
    if (evidence := document.get("resource_evidence")) is None:
        declared = document.get("resource_declared_formats") or ()
        return _ADDED.intersection(
            name for value in declared for name in _declared(value)[0]
        )
    return _ADDED.intersection(
        value for entry in evidence for value in resource_formats(entry)[0]
    )


def _query_format_state(
    meta: Mapping[str, Any], name: str, declared: Collection[str]
):
    if name not in _ADDED:
        return format_state(meta, name)
    if name in declared:
        return "present"
    return "absent" if meta["formats_complete"] else "unknown"


def _query_format_terms(name: str, format_keys: Mapping[str, list[str]]):
    if name not in _ADDED:
        return _format_terms(name)
    c = _comparison
    keys = format_keys.get(name)
    if not keys:
        return c("record", "==", False), c("formats_complete", "==", True)
    return c("_id", "in", keys), _logic(
        "AND",
        c("formats_complete", "==", True),
        c("_id", "not in", keys),
    )


def compile_filters(
    conditions: Mapping[str, Any],
    *,
    format_keys: Mapping[str, list[str]] | None = None,
    title_periods: Mapping[str, tuple[int, int]] | None = None,
):
    """Produce disjoint match/outside filters; unknown is their complement.

    They cover the time and the files. The choices are not in them, because
    index.outside_choices leaves their datasets out by ID.
    """
    terms = partial(_query_format_terms, format_keys=format_keys or {})
    return _compile_filters(
        validate_conditions(conditions), terms, title_periods or {}
    )


def classify_parts(
    meta: Mapping[str, Any],
    conditions: Mapping[str, Any],
    *,
    declared: Collection[str] = (),
    place_state: str | None = None,
):
    """Per-condition states: imperative, independent of the filter AST."""
    query = validate_conditions(conditions)
    parts = {}
    if "place" in query:
        if place_state not in ("match", "outside", "unknown"):
            raise ValueError("missing spatial classification")
        parts["place"] = place_state
    return {
        **parts,
        **_classify_parts(
            meta,
            query,
            lambda name: _query_format_state(meta, name, declared),
        ),
    }

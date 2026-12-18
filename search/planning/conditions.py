"""Query-time condition states and index filters over projected metadata.

Query rules admit verified supplemental formats and count a known endpoint
within the requested period as evidence of overlap.
"""

import re
from functools import partial
from typing import Literal, get_args

from search.catalog.formats import canonical_format, extension_format
from search.planning.predicates import FORMATS as INDEX_FORMATS
from search.planning.predicates import FormatName as IndexFormatName
from search.planning.predicates import (
    _checked_group,
    _classify_parts,
    _comparison,
    _compile_filters,
    _format_terms,
    _logic,
    checked_bbox,
    combine,
    format_state,
)
from search.planning.predicates import (
    validate_conditions as _validate_index_conditions,
)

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

FORMAT_SPELLINGS = {"GEOPACKAGE": "GPKG", "GEOTIF": "GEOTIFF"}
MEDIA_TYPE_FORMATS = {
    "APPLICATION/GEOPACKAGE+SQLITE3": "GPKG",
    "APPLICATION/VND.RAR": "RAR",
    "APPLICATION/X-7Z-COMPRESSED": "7Z",
    "AUDIO/WAV": "WAV",
    "AUDIO/X-WAV": "WAV",
    "IMAGE/HEIC": "HEIC",
    "TEXT/MARKDOWN": "MD",
    "VIDEO/MP4": "MP4",
    "VIDEO/X-MSVIDEO": "AVI",
}
_ADDED = frozenset(ADDED_FORMATS)


def _declared_format(value):
    token = value.strip().upper().removeprefix(".")
    return canonical_format(value) or token


MAX_BOX_DEGREES = 10
_BOX_COORD = r"-?[0-9]{1,3}\.[0-9]{7}"
MAP_AREA = (
    r"(?:county:[0-9]{5}(?:[0-9]{3})?"
    rf"|bbox:{_BOX_COORD}(?:,{_BOX_COORD}){{3}})"
)
_REGION_NAMES = {
    # Atomic Energy Council, 我國民眾對電力暨綠色電力願付價格之研究.
    # MOTC Institute of Transportation, 區域整體運輸規劃系列研究.
    "北部": "北臺灣 臺灣北部 臺灣的北部 北臺區域",
    "中部": "中臺灣 臺灣中部 臺灣的中部 中臺區域",
    "南部": "南臺灣 臺灣南部 臺灣的南部 南臺區域",
    # Highway Bureau, 七個區域生活圈. 花東 is Hualien and Taitung.
    "東部": "東臺灣 臺灣東部 臺灣的東部 東臺區域 花東 花東兩縣",
    # NCDR TCCIP 18分區 uses 外島. NDC 國土空間發展策略 uses 澎金馬.
    "離島": "外島 澎金馬 金馬澎",
    # NDC 國土空間發展策略 uses 西部, outside the catalog region filter.
    "西部": "西臺灣 臺灣西部 臺灣的西部",
    # Compound directions are outside it too. Their full names keep 北部
    # and 南部 from matching inside 東北部, 西南部 or 中南部.
    **{
        name: f"臺灣{name} 臺灣的{name}"
        for name in ("東北部", "西北部", "東南部", "西南部", "中南部")
    },
}
_SIMPLIFIED_REGION = str.maketrans("灣東離島兩縣馬區", "湾东离岛两县马区")
REGION_ALIASES = {
    spelling: region
    for region, names in _REGION_NAMES.items()
    for name in (region, *names.split())
    for form in (name, name.replace("臺", "台"))
    for spelling in (form, form.translate(_SIMPLIFIED_REGION))
}
_REGION_NAME_SUFFIX = (
    r"(?:科技)?大[學学]|研究[會会]|科[學学][園园][區区]|[縱纵]谷"
)
CHINESE_REGIONS = (
    "(?:"
    + "|".join(
        (r"(?<!宜)" if name.startswith(("花東", "花东")) else "")
        + name
        + rf"(?!{_REGION_NAME_SUFFIX})"
        for name in sorted(REGION_ALIASES, key=lambda name: (-len(name), name))
    )
    + r")(?:地[區区])?"
)

PLACE_KEY = (
    r"^(?:region:(?:北部|中部|南部|東部|離島)"
    r"|(?:near|prefer):[0-9]{5}(?:[0-9]{3})?"
    r"|county:[0-9]{8}"
    r"|radius:[0-9]{1,3}\.[0-9]{7},[0-9]{1,2}\.[0-9]{7},"
    rf"[0-9]{{1,3}}\.[0-9]{{6}}|{MAP_AREA})$"
)


def is_area_preference(key):
    return key is not None and key.startswith("prefer:")


def is_map_area(key):
    return key is not None and re.fullmatch(MAP_AREA, key) is not None


def map_bounds(key):
    west, south, east, north = checked_bbox(
        [float(value) for value in key.removeprefix("bbox:").split(",")]
    )
    if not (
        0 < round(east - west, 7) <= MAX_BOX_DEGREES
        and 0 < round(north - south, 7) <= MAX_BOX_DEGREES
    ):
        raise ValueError("map box side length outside bounds")
    return west, south, east, north


def checked_map_area(key):
    if not re.fullmatch(MAP_AREA, key):
        raise ValueError("invalid map area")
    if key.startswith("bbox:"):
        bounds = map_bounds(key)
        values = (0.0 if value == 0 else value for value in bounds)
        return "bbox:" + ",".join(f"{value:.7f}" for value in values)

    from search.catalog.spatial import areas

    if key.removeprefix("county:") not in areas():
        raise ValueError("unknown administrative area")
    return key


def validate_conditions(conditions):
    if isinstance(conditions, dict) and "place" in conditions:
        place = conditions["place"]
        if (
            not isinstance(place, str)
            or not re.fullmatch(PLACE_KEY, place)
            or is_area_preference(place)
        ):
            raise ValueError("invalid place condition")
        validated = validate_conditions(
            {key: value for key, value in conditions.items() if key != "place"}
        )
        if is_map_area(place):
            place = checked_map_area(place)
        return {**validated, "place": place}
    if not isinstance(conditions, dict) or "formats" not in conditions:
        return _validate_index_conditions(conditions)
    validated = _validate_index_conditions(
        {key: value for key, value in conditions.items() if key != "formats"}
    )
    validated["formats"] = _checked_group(
        conditions["formats"], lambda value: value in FORMATS
    )
    return validated


def supplemental_formats(document):
    """Read supplemental formats from verified per-resource evidence."""
    if (evidence := document.get("resource_evidence")) is None:
        declared = document.get("resource_declared_formats") or ()
        return _ADDED.intersection(map(_declared_format, declared))
    return _ADDED.intersection(
        value
        for entry in evidence
        for value in (
            None
            if entry.get("conflict")
            else _declared_format(entry["declared"]),
            extension_format(entry["extensions"]),
        )
    )


def _query_format_state(meta, name, declared):
    if name not in _ADDED:
        return format_state(meta, name)
    if name in declared:
        return "present"
    return "absent" if meta["formats_complete"] else "unknown"


def _query_format_terms(name, format_urls):
    if name not in _ADDED:
        return _format_terms(name)
    c = _comparison
    urls = format_urls.get(name)
    if not urls:
        return c("record", "==", False), c("formats_complete", "==", True)
    return c("url", "in", urls), _logic(
        "AND",
        c("formats_complete", "==", True),
        c("url", "not in", urls),
    )


def compile_filters(conditions, *, format_urls=None):
    """Produce disjoint match/outside filters; unknown is their complement."""
    terms = partial(_query_format_terms, format_urls=format_urls or {})
    return _compile_filters(
        validate_conditions(conditions), terms, partial_endpoints=True
    )


def classify_parts(meta, conditions, *, declared=(), place_state=None):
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
            partial_endpoints=True,
        ),
    }


def classify(meta, conditions, *, declared=(), place_state=None):
    """Reference dataset state for all conditions combined."""
    return combine(
        classify_parts(
            meta, conditions, declared=declared, place_state=place_state
        ).values()
    )

"""Format notices for applied and omitted search conditions."""

import re

from search.catalog import spatial
from search.catalog.query import MAX_QUERY_CHARS
from search.planning.conditions import is_area_preference
from search.planning.contract import checked_query

from . import english_regions
from .calendar_ranges import (
    excluded_range_label,
)
from .file_grounding import (
    stated_formats,
)
from .notice_codes import NoticeText, coded
from .public_replies import MESSAGES

DIRECTION_CONDITION = "地區篩選"
DISTANCE_CONDITION = "附近或距離篩選"
UNRESOLVED_PERIOD = "未能確定的搜尋期間"
UNAPPLIED_FORMAT = "無法套用的檔案格式"
UNCONFIRMED_EXTENSION = "無法確認的副檔名"


def area_label(key):
    if key.startswith("county:"):
        return spatial.area_name(key.removeprefix("county:"))
    if key.startswith("bbox:"):
        return "地圖框選"
    if is_area_preference(key):
        code = key.removeprefix("prefer:")
        return f"{spatial.area_name(code)}（優先排序）"
    return spatial.area_definition(key)[0]


def period_label(start, end):
    return excluded_range_label((start, end)).removeprefix("排除 ")


_OMISSION_CATEGORIES = {
    DIRECTION_CONDITION: "area_filter",
    DISTANCE_CONDITION: "distance_filter",
    UNRESOLVED_PERIOD: "unresolved_period",
    UNAPPLIED_FORMAT: "unsupported_format",
    UNCONFIRMED_EXTENSION: "unconfirmed_extension",
    "地區": "place",
    "附近地區": "nearby_area",
    "指定期別": "specified_period",
    "資料最後更新日期": "last_updated_date",
    "資料上架或發布日期": "publication_date",
    "無法確認的檔案格式": "unconfirmed_format",
    "衝突的檔案格式": "conflicting_format",
    "衝突的副檔名": "conflicting_extension",
    "壓縮檔": "archive_format",
    "試算表": "spreadsheet_format",
    "可編輯文件": "editable_format",
}


_OMISSION_OPERANDS = {
    "副檔名": "extension",
    "納入格式": "include_format",
    "排除格式": "exclude_format",
    "撤回格式": "remove_included_format",
    "撤回納入格式": "remove_included_format",
    "撤回排除格式": "remove_excluded_format",
    "變更格式模式為": "format_mode",
    "納入副檔名": "include_extension",
    "排除副檔名": "exclude_extension",
    "撤回副檔名": "remove_included_extension",
    "撤回納入副檔名": "remove_included_extension",
    "撤回排除副檔名": "remove_excluded_extension",
    "變更副檔名模式為": "extension_mode",
    "設定涵蓋期間起點為": "set_coverage_start",
    "設定涵蓋期間終點為": "set_coverage_end",
    "清除涵蓋期間起點": "clear_coverage_start",
    "清除涵蓋期間終點": "clear_coverage_end",
}
_NOTICE_DATE = re.compile(
    r"(\d{4})(?: 年)?(?: (\d{1,2}) 月(?: (\d{1,2}) 日)?)?"
)


def _civil_values(value):
    parts = value.split("～")
    matches = [_NOTICE_DATE.fullmatch(part) for part in parts]
    if len(parts) > 2 or not all(matches) or "年" not in value:
        return ""
    return " ".join(
        "-".join(part.zfill(2) for part in match.groups() if part)
        for match in matches
        if match is not None
    )


_NOTICE_OPEN_PERIOD = re.compile(r"(.+?)(以前|起)")


def _omission_period(value, excluded):
    prefix = "excluded_" if excluded else ""
    if match := _NOTICE_OPEN_PERIOD.fullmatch(value):
        period = _civil_values(match[1])
        bound = "before" if match[2] == "以前" else "after"
        return f"{prefix}period_{bound} {period}" if period else None
    if period := _civil_values(value):
        return f"{prefix}period {period}"
    return None


def _omission_category(value):
    if category := _OMISSION_CATEGORIES.get(value):
        return category
    if region := english_regions.stated_region_name(value):
        return f"region {region}"
    prefix, _, operand = value.partition(" ")
    if operand and (category := _OMISSION_OPERANDS.get(prefix)):
        return f"{category} {operand}"
    if prefix == "排除" and operand.startswith("."):
        return f"exclude_extension {operand}"
    if prefix == "排除" and (named := stated_formats(operand)):
        return (
            f"exclude_format {' / '.join(map(_format_label, sorted(named)))}"
        )
    if value.startswith("地區（") and value.endswith("）"):
        return "area_list " + value.removeprefix("地區（").removesuffix("）")
    return _omission_period(value.removeprefix("排除 "), prefix == "排除")


def omission_labels(values):
    for value in values:
        if category := _omission_category(value):
            yield {"kind": "category", "value": category}
        elif value.startswith("排除"):
            yield {"kind": "excluded", "value": value[2:].strip()}
        else:
            yield {"kind": "literal", "value": value}


_OMISSION_EXPLANATIONS = {
    "unsupported": "目前無法依此篩選，未套用。",
    "format": "這些格式目前無法篩選。",
    "period": "請在資料集頁面確認各期資料。",
}


_FORMAT_LABELS = {
    "GEOJSON": "GeoJSON",
    "GPKG": "GeoPackage (GPKG)",
    "GEOTIFF": "GeoTIFF",
    "PARQUET": "Parquet",
    "R SCRIPT": "R script",
}
_TERMINAL_PUNCTUATION = " .。．!！?？;；,，"


def _format_label(value: str) -> str:
    return _FORMAT_LABELS.get(value, value)


def _omission_label(value: str) -> str:
    value = value.rstrip(_TERMINAL_PUNCTUATION)
    prefix, _, operand = value.rpartition(" ")
    if prefix in _OMISSION_OPERANDS or prefix == "排除":
        return f"{prefix} {_format_label(operand)}"
    return _format_label(value)


_OMISSION_PREFIX = "未套用的條件："


def omitted_notice(values, explanation=None):
    values = [
        label
        for label in dict.fromkeys(map(_omission_label, values))
        if any(char.isalnum() for char in label.removeprefix("排除"))
    ]
    if not values:
        return NoticeText("")
    return coded(
        "conditions_omitted",
        f"{_OMISSION_PREFIX}{'、'.join(values)}。"
        + _OMISSION_EXPLANATIONS.get(explanation or "", ""),
        labels=list(omission_labels(values)),
        **({"explanation": explanation} if explanation else {}),
    )


def excluded_places_notice(names):
    """Name the places that the search cannot leave out, and say so."""
    if not names:
        return ""
    labels = [f"排除 {name}" for name in names]
    return coded(
        "place_exclusion_unapplied",
        omitted_notice(labels) + MESSAGES["place_exclusion_unapplied"],
        labels=list(omission_labels(labels)),
    )


def ambiguous_place_notice(name, codes):
    """List the areas that share a name, because the user can pick one."""
    options = list(dict.fromkeys(map(spatial.area_name, codes)))
    return coded(
        "ambiguous_place",
        f"{name}可指{'、'.join(options)}，可在地區選單指定。",
        value=name,
        options=options,
        count=len(options),
    )


def other_clause_notice(clauses):
    text = ", ".join(
        clause.rstrip(_TERMINAL_PUNCTUATION) for clause in clauses
    )
    excerpt = checked_query(text[:MAX_QUERY_CHARS])
    if len(text) > MAX_QUERY_CHARS:
        excerpt += "…"
    return omitted_notice([f"「{excerpt}」"], "unsupported")

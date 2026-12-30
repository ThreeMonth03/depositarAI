"""Format notices for applied and omitted search conditions."""

import re
from collections.abc import Iterable, Sequence

from depositarai.api.retrieval.schemas import RetrievalResponse
from depositarai.catalog import spatial
from depositarai.catalog.choices import Choice
from depositarai.catalog.query import MAX_QUERY_CHARS
from depositarai.catalog.regions import ENGLISH_COUNTY_NAMES
from depositarai.conditions.query import is_area_preference
from depositarai.query_text import checked_query

from .dates.calendar_ranges import date_text, range_text
from .format_wording import (
    stated_formats,
)
from .places import english_regions
from .wire.notice_codes import NoticeText, coded
from .wire.public_replies import MESSAGES
from .wire.types import SearchState


def area_label(key: str, *, english: bool = False):
    if english:
        return _english_area(key)
    if key.startswith("county:"):
        return spatial.area_name(key.removeprefix("county:"))
    if key.startswith("bbox:"):
        return "地圖框選"
    if is_area_preference(key):
        code = key.removeprefix("prefer:")
        return f"{spatial.area_name(code)}（優先排序）"
    return spatial.area_definition(key)[0]


def _english_area(key: str):
    """Name an area like the English page, where a town has no English name."""
    kind, _, value = key.partition(":")
    if kind == "bbox":
        return "map selection"
    if kind == "radius":
        lon, lat, radius = map(float, value.split(","))
        label = f"within {radius:g} km of {lon:.10g}, {lat:.10g}"
        limited = radius == spatial.MAX_RADIUS_KM
        return f"{label} (the search limit)" if limited else label
    if kind in {"near", "region"}:
        codes = spatial.area_codes(key)
        names = " / ".join(map(_english_name, codes))
        if kind == "region":
            return names
        return f"near {_english_area(f'county:{codes[0]}')} ({names})"
    county = _english_name(value[:5])
    return f"{_english_name(value)}, {county}" if len(value) == 8 else county


def _english_name(code: str):
    return ENGLISH_COUNTY_NAMES.get(code) or spatial.areas()[code][0]


def period_label(start: str | None, end: str | None):
    if start is None:
        assert end is not None
        return f"{date_text(end)}以前"
    return range_text(start, end) if end else f"{date_text(start)}起"


_OMISSION_CATEGORIES = {
    "地區": "place",
    "壓縮檔": "archive_format",
    "試算表": "spreadsheet_format",
    "可編輯文件": "editable_format",
}


_NOTICE_DATE = re.compile(
    r"(\d{4})(?: 年)?(?: (\d{1,2}) 月(?: (\d{1,2}) 日)?)?"
)


def _civil_values(value: str):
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


def _omission_period(value: str, excluded: bool):
    prefix = "excluded_" if excluded else ""
    if match := _NOTICE_OPEN_PERIOD.fullmatch(value):
        period = _civil_values(match[1])
        bound = "before" if match[2] == "以前" else "after"
        return f"{prefix}period_{bound} {period}" if period else None
    if period := _civil_values(value):
        return f"{prefix}period {period}"
    return None


def _omission_category(value: str):
    if category := _OMISSION_CATEGORIES.get(value):
        return category
    if region := english_regions.stated_region_name(value):
        return f"region {region}"
    prefix, _, operand = value.partition(" ")
    if prefix == "排除" and operand.startswith("."):
        return f"exclude_extension {operand}"
    if prefix == "排除" and (named := stated_formats(operand)):
        return (
            f"exclude_format {' / '.join(map(_format_label, sorted(named)))}"
        )
    return _omission_period(value.removeprefix("排除 "), prefix == "排除")


def omission_labels(values: Iterable[str]):
    for value in values:
        if category := _omission_category(value):
            yield {"kind": "category", "value": category}
        elif value.startswith("排除"):
            yield {"kind": "excluded", "value": value[2:].strip()}
        else:
            yield {"kind": "literal", "value": value}


_OMISSION_EXPLANATIONS = {"unsupported": "目前無法依此篩選，未套用。"}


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
    if prefix == "排除":
        return f"{prefix} {_format_label(operand)}"
    return _format_label(value)


_OMISSION_PREFIX = "未套用的條件："


def omitted_notice(values: Iterable[str], explanation: str | None = None):
    values = [
        label
        for label in dict.fromkeys(map(_omission_label, values))
        if any(char.isalnum() for char in label.removeprefix("排除"))
    ]
    if not values:
        return NoticeText("")
    if explanation == "removed":
        names = "、".join(f"「{name}」" for name in values)
        return coded(
            "conditions_omitted",
            f"已移除{names}的限制，結果仍可能包含{names}。",
            # Older pages can explain the unsupported exclusion.
            labels=[{"kind": "excluded", "value": name} for name in values],
            explanation="unsupported",
        )
    return coded(
        "conditions_omitted",
        f"{_OMISSION_PREFIX}{'、'.join(values)}。"
        + _OMISSION_EXPLANATIONS.get(explanation or "", ""),
        labels=list(omission_labels(values)),
        **({"explanation": explanation} if explanation else {}),
    )


def unchecked_area(search: RetrievalResponse):
    """Explain a failed membership lookup without losing the chosen area."""
    place = search.parsed_conditions.place
    assert place is not None
    explanation = (
        "清單可能包含其他地區的資料。"
        if search.applied_conditions
        else "你唯一的篩選條件暫時無法套用，請再試一次。"
    )
    return coded(
        "conditions_omitted",
        f"未套用：{area_label(place)}。{explanation}",
        labels=[{"kind": "category", "value": f"place {place}"}],
    )


def unset_choice_notice(choice: Choice, phrases: Iterable[str]):
    """Name phrases that set no condition, and the button that can set it.

    It doesn't say what the person meant, because the model may have read
    "none that forbids X" as "no X".
    """
    named, name = " / ".join(dict.fromkeys(phrases)), choice.label.zh
    return coded(
        "conditions_omitted",
        f"{_OMISSION_PREFIX}「{named}」"
        f"（要依{name}篩選，請用結果上方的「{name}」按鈕）。",
        labels=[{"kind": "category", "value": f"{choice.name} {named}"}],
    )


def excluded_places_notice(names: Sequence[str]):
    """Name the places that the search cannot leave out, and say so."""
    if not names:
        return ""
    labels = [f"排除 {name}" for name in names]
    return coded(
        "place_exclusion_unapplied",
        omitted_notice(labels) + MESSAGES["place_exclusion_unapplied"],
        labels=list(omission_labels(labels)),
    )


def searched_as_text_notice(words: Sequence[str]):
    """Name the words that the search looks for but does not filter by."""
    if not words:
        return ""
    words = list(dict.fromkeys(words))
    return coded(
        "searched_as_text",
        "、".join(f"「{word}」" for word in words)
        + "只當成搜尋文字，沒有當成篩選條件。"
        "要用來篩選，請用結果上方的篩選條件。",
        labels=list(omission_labels(words)),
    )


def ambiguous_place_notice(
    name: str, codes: list[str], *, offered: bool = False
):
    """List the areas that share a name, because the user can pick one."""
    options = list(dict.fromkeys(map(spatial.area_name, codes)))
    return coded(
        "ambiguous_place",
        f"{name}可指{'、'.join(options)}。"
        + ("請選擇你指的地點。" if offered else ""),
        value=name,
        options=options,
        count=len(options),
        **({"codes": codes} if offered else {}),
    )


def place_notices(state: SearchState):
    return [
        ambiguous_place_notice(
            name,
            [area.partition(":")[2] for area in choice.areas],
            offered=True,
        )
        for name, choice in state.place_choices.items()
    ]


def other_clause_notice(clauses: Iterable[str]):
    text = ", ".join(
        clause.rstrip(_TERMINAL_PUNCTUATION) for clause in clauses
    )
    excerpt = checked_query(text[:MAX_QUERY_CHARS])
    if len(text) > MAX_QUERY_CHARS:
        excerpt += "…"
    return omitted_notice([f"「{excerpt}」"], "unsupported")

"""Normalize public catalog metadata identically for builders and readers."""

import html
import math
import re
import unicodedata
import uuid
from collections.abc import Mapping, MutableMapping
from html.parser import HTMLParser
from typing import Any, Optional

from . import regions, resources
from .policy import INFERRED_CONDITION_ROWS, InferredLanguage, derived_coverage
from .spatial import catalog_extent


class MetadataError(ValueError):
    """The raw source violates a catalog metadata invariant."""


MAX_RESOURCES = 256


STRING_LIMITS = {
    "slug": 256,
    "title": 512,
    "notes": 32_768,
    "remarks": 32_768,
    "process_step": 32_768,
    "person": 512,
    "organization": 512,
    "license": 512,
    "date": 128,
    "resource_id": 128,
    "resource_name": 512,
    "resource_description": 16_384,
    "resource_format": 128,
    "resource_mimetype": 256,
    "resource_url": 2_048,
    "list_item": 512,
    "fess_important_content": 16_384,
    "fess_content": 50_000,
    "resource_context_name": resources.MAX_RESOURCE_NAME_CHARS,
    "resource_context_column": resources.MAX_COLUMN_CHARS,
    "resource_context_index_text": resources.MAX_INDEX_TEXT_CHARS,
}


ARRAY_LIMITS = {
    "keywords": 128,
    "tags": 128,
    "language": 32,
    "data_type": 64,
    "groups": 64,
    "resources": MAX_RESOURCES,
}


_BIDI_CODEPOINTS = frozenset(
    [0x061C, 0x200E, 0x200F, 0x202A, 0x202B, 0x202C, 0x202D, 0x202E]
    + list(range(0x2066, 0x206A))
)


_SUPPRESSED_TAG_TOKEN_RE = re.compile(
    r"<\s*(?:(/)\s*)?(script|style|noscript)\b", re.IGNORECASE
)


_WHITESPACE_RE = re.compile(r"\s+")

# Han (unified, extensions and compatibility), kana, bopomofo,
# ideographic punctuation and East Asian width forms used as punctuation.
# Korean uses spaces between words, including at Hangul–Han boundaries.
_CJK_CHARS = (
    "\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
    "\U00020000-\U0002ee5f\U0002f800-\U0002fa1f"
    "\U00030000-\U0003347f"
    "\u3040-\u30ff\u31f0-\u31ff\uff66-\uff9f"
    "\U0001aff0-\U0001afff\U0001b000-\U0001b16f"
    "\u3100-\u312f\u31a0-\u31bf"
    "\u3001-\u303f\uff01\uff08\uff09\uff0c\uff0e"
    "\uff1a\uff1b\uff1f\uff3b\uff3d\uff5b\uff5d\uff5f-\uff65"
)
_CJK_WHITESPACE_RE = re.compile(rf"(?<=[{_CJK_CHARS}])\s+(?=[{_CJK_CHARS}])")


def join_cjk_file_text(value: str) -> str:
    """Join adjacent Han, kana, bopomofo and supported punctuation."""
    return _CJK_WHITESPACE_RE.sub("", value)


class _TextExtractor(HTMLParser):
    _SUPPRESSED = frozenset({"script", "style", "noscript"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._suppressed: list[str] = []

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, Optional[str]]]
    ) -> None:
        normalized = tag.casefold()
        if normalized in self._SUPPRESSED:
            self._suppressed.append(normalized)

    def handle_startendtag(
        self, tag: str, attrs: list[tuple[str, Optional[str]]]
    ) -> None:
        return

    def handle_endtag(self, tag: str) -> None:
        normalized = tag.casefold()
        if self._suppressed and normalized == self._suppressed[-1]:
            self._suppressed.pop()

    def handle_data(self, data: str) -> None:
        if self._suppressed:
            # HTMLParser treats script/style bodies as raw text, so a nested
            # suppressed tag can otherwise be invisible to start/end handlers.
            # A raw opening tag therefore deepens suppression.  Raw closing
            # tags must not unwind it: HTMLParser separately delivers the
            # actual raw-element close to handle_endtag.  Requiring exact LIFO
            # closes keeps malformed/unbalanced markup fail-closed; none of
            # this data is ever emitted.
            self._track_raw_openings(data)
            return
        self.parts.append(data)

    def _track_raw_openings(self, data: str) -> None:
        start = 0
        while match := _SUPPRESSED_TAG_TOKEN_RE.search(data, start):
            end = data.find(">", match.end())
            if end < 0:
                break
            closing, raw_tag = match.groups()
            if not closing:
                self._suppressed.append(raw_tag.casefold())
            start = end + 1


def _increment(
    counters: MutableMapping[str, Any], key: str, amount: int = 1
) -> None:
    counters[key] = int(counters.get(key, 0)) + amount


def _clean_unicode(extracted: str, counters: MutableMapping[str, Any]) -> str:
    """Remove controls and normalize whitespace in extracted text."""
    clean_chars: list[str] = []
    control_count = 0
    bidi_count = 0
    for character in unicodedata.normalize("NFKC", extracted):
        codepoint = ord(character)
        category = unicodedata.category(character)
        if codepoint in _BIDI_CODEPOINTS:
            bidi_count += 1
            continue
        if category in ("Cc", "Cf"):
            control_count += 1
            if character in "\t\n\r\f":
                clean_chars.append(" ")
            continue
        clean_chars.append(character)
    if control_count:
        _increment(counters, "control_characters_removed", control_count)
    if bidi_count:
        _increment(counters, "bidi_characters_removed", bidi_count)

    cleaned = _WHITESPACE_RE.sub(" ", "".join(clean_chars)).strip()
    return unicodedata.normalize("NFKC", cleaned)


def _extract_plain_text(
    value: str,
    counters: MutableMapping[str, Any],
    field_name: str,
    *,
    join_cjk: bool,
) -> str:
    value = html.unescape(value)
    if join_cjk:
        # NFKC folds fullwidth punctuation into ASCII punctuation.
        value = join_cjk_file_text(value)
    value = unicodedata.normalize("NFKC", value)
    parser = _TextExtractor()
    try:
        parser.feed(value)
        parser.close()
    except Exception as exc:
        raise MetadataError("%s contains malformed HTML" % field_name) from exc
    extracted = " ".join(parser.parts)
    if extracted != value:
        _increment(counters, "html_fields_cleaned")
    return extracted


def _clean_text(
    value: Any,
    limit_name: str,
    counters: MutableMapping[str, Any],
    field_name: str,
    *,
    required: bool = False,
    truncate: bool = True,
    join_cjk: bool = False,
) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise MetadataError("%s must be a string or null" % field_name)

    extracted = _extract_plain_text(
        value, counters, field_name, join_cjk=join_cjk
    )
    cleaned = _clean_unicode(extracted, counters)
    if join_cjk:
        # HTML and control cleanup can expose additional whitespace runs.
        cleaned = unicodedata.normalize("NFKC", join_cjk_file_text(cleaned))
    limit = STRING_LIMITS[limit_name]
    if len(cleaned) > limit:
        if not truncate:
            raise MetadataError("%s exceeds its character limit" % field_name)
        marker = "...[truncated]"
        cleaned = cleaned[: limit - len(marker)] + marker
        _increment(counters, "truncated_fields")
    if value != cleaned:
        _increment(counters, "normalized_fields")
    if required and not cleaned:
        raise MetadataError(
            "%s must not be empty after normalization" % field_name
        )
    return cleaned


def _unique_names(
    names: list[str], counters: MutableMapping[str, Any], counter: str
) -> list[str]:
    """Sort names, keeping one of those that differ only in case."""
    unique = {name.casefold(): name for name in names}
    if len(unique) != len(names):
        _increment(counters, counter, len(names) - len(unique))
    return sorted(unique.values(), key=lambda name: (name.casefold(), name))


def _clean_string_list(
    value: Any,
    list_name: str,
    counters: MutableMapping[str, Any],
) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise MetadataError("%s must be an array" % list_name)
    if len(value) > ARRAY_LIMITS[list_name]:
        raise MetadataError("%s exceeds its item limit" % list_name)
    items = [
        _clean_text(
            item, "list_item", counters, "%s item" % list_name, required=True
        )
        for item in value
    ]
    return _unique_names(items, counters, "duplicate_list_items_removed")


def _clean_named_list(
    value: Any,
    list_name: str,
    counters: MutableMapping[str, Any],
) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise MetadataError("%s must be an array" % list_name)
    if len(value) > ARRAY_LIMITS[list_name]:
        raise MetadataError("%s exceeds its item limit" % list_name)
    result: list[str] = []
    for item in value:
        if isinstance(item, str):
            candidate = item
        elif isinstance(item, dict):
            candidate = (
                item.get("display_name")
                or item.get("title")
                or item.get("name")
                or ""
            )
        else:
            raise MetadataError(
                "%s items must be strings or objects" % list_name
            )
        result.append(
            _clean_text(
                candidate,
                "list_item",
                counters,
                "%s item" % list_name,
                required=True,
            )
        )
    return _unique_names(result, counters, "duplicate_list_items_removed")


def _parse_size(value: Any) -> Optional[float]:
    if value in (None, ""):
        return None
    if isinstance(value, bool):
        raise MetadataError(
            "resource size must be a non-negative finite number"
        )
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise MetadataError(
            "resource size must be a non-negative finite number"
        ) from exc
    if not math.isfinite(parsed) or parsed < 0:
        raise MetadataError(
            "resource size must be a non-negative finite number"
        )
    if parsed.is_integer():
        return int(parsed)
    return parsed


def _parse_coordinate(value: Any) -> float:
    if isinstance(value, bool):
        raise MetadataError("bbox coordinates must be finite numbers")
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise MetadataError("bbox coordinates must be finite numbers") from exc
    if not math.isfinite(parsed):
        raise MetadataError("bbox coordinates must be finite numbers")
    return 0.0 if parsed == 0 else parsed


def _normalize_bbox(package: Mapping[str, Any]) -> dict[str, Any]:
    names = ("x_min", "y_min", "x_max", "y_max")
    raw = [package.get(name) for name in names]
    present = [item not in (None, "") for item in raw]
    if not any(present):
        return {
            "status": "absent",
            "x_min": None,
            "y_min": None,
            "x_max": None,
            "y_max": None,
        }
    if not all(present):
        coordinates: list[Optional[float]] = []
        try:
            coordinates = [
                _parse_coordinate(item) if flag else None
                for item, flag in zip(raw, present)
            ]
        except MetadataError:
            return {
                "status": "invalid",
                "x_min": None,
                "y_min": None,
                "x_max": None,
                "y_max": None,
            }
        return dict(
            zip(("status",) + names, ("partial",) + tuple(coordinates))
        )
    try:
        coordinates_full = [_parse_coordinate(item) for item in raw]
    except MetadataError:
        return {
            "status": "invalid",
            "x_min": None,
            "y_min": None,
            "x_max": None,
            "y_max": None,
        }
    if (
        coordinates_full[0] > coordinates_full[2]
        or coordinates_full[1] > coordinates_full[3]
    ):
        return {
            "status": "invalid",
            "x_min": None,
            "y_min": None,
            "x_max": None,
            "y_max": None,
        }
    return dict(
        zip(("status",) + names, ("complete",) + tuple(coordinates_full))
    )


def _normalize_temporal(
    package: Mapping[str, Any], counters: MutableMapping[str, Any]
) -> dict[str, Any]:
    start = _clean_text(
        package.get("start_time"), "date", counters, "start_time"
    )
    end = _clean_text(package.get("end_time"), "date", counters, "end_time")
    created = _clean_text(
        package.get("created_time"), "date", counters, "created_time"
    )
    if start and end:
        status = "complete"
    elif start or end:
        status = "partial"
    else:
        status = "absent"
    return {
        "status": status,
        "start": start or None,
        "end": end or None,
        "created": created or None,
    }


def _normalize_resource(
    resource: Any,
    counters: MutableMapping[str, Any],
    dataset_id: str,
) -> dict[str, Any]:
    if not isinstance(resource, dict):
        raise MetadataError(
            "resources for %s must contain objects" % dataset_id
        )
    return {
        "id": _clean_text(
            resource.get("id"),
            "resource_id",
            counters,
            "resource.id",
            truncate=False,
        ),
        "name": _clean_text(
            resource.get("name"), "resource_name", counters, "resource.name"
        ),
        "description": _clean_text(
            resource.get("description"),
            "resource_description",
            counters,
            "resource.description",
        ),
        "format": _clean_text(
            resource.get("format"),
            "resource_format",
            counters,
            "resource.format",
        ),
        "mimetype": _clean_text(
            resource.get("mimetype"),
            "resource_mimetype",
            counters,
            "resource.mimetype",
        ),
        "url": _clean_text(
            resource.get("url"),
            "resource_url",
            counters,
            "resource.url",
            truncate=False,
        ),
        "size": _parse_size(resource.get("size")),
        "created": _clean_text(
            resource.get("created"), "date", counters, "resource.created"
        ),
        "last_modified": _clean_text(
            resource.get("last_modified"),
            "date",
            counters,
            "resource.last_modified",
        ),
    }


def package_identity(
    package: Any, counters: MutableMapping[str, Any]
) -> tuple[str, str, str]:
    """Validate public admission and derive the dataset identity."""
    if not isinstance(package, dict):
        raise MetadataError("each JSON Lines record must be an object")
    if package.get("private") is not False:
        raise MetadataError("every dataset must have private=false")
    if package.get("state") != "active":
        raise MetadataError("every dataset must have state=active")
    if package.get("type") != "dataset":
        raise MetadataError("every dataset must have type=dataset")

    raw_id = package.get("id")
    if not isinstance(raw_id, str):
        raise MetadataError("dataset id must be a canonical UUID string")
    try:
        dataset_id = str(uuid.UUID(raw_id))
    except (ValueError, AttributeError) as exc:
        raise MetadataError(
            "dataset id must be a canonical UUID string"
        ) from exc
    if raw_id.casefold() != dataset_id:
        raise MetadataError("dataset id must use canonical UUID spelling")

    slug = _clean_text(
        package.get("name"),
        "slug",
        counters,
        "name",
        required=True,
        truncate=False,
    )
    if "@" in slug:
        raise MetadataError("dataset slug must not contain an at-sign token")
    try:
        return dataset_id, slug, resources.canonical_dataset_url(slug)
    except ValueError as exc:
        raise MetadataError("dataset slug has no public link") from exc


_TEXT_TOKEN = re.compile(r"\S+")
_LINK = re.compile(r"(?:https?://|www\.)\S+", re.I)
_EMAIL = re.compile(r"\S+@\S+")


def _language_token(match):
    token = match[0]
    if _EMAIL.fullmatch(token):
        return " "
    return _LINK.sub(" ", token)


_LANGUAGE_ORDINAL = re.compile(r"第\s*\d+\s*[号號巻卷]")
_WORDS = re.compile(r"[a-z]+", re.I | re.ASCII)
# Distinct function words give stronger evidence than names or loanwords.
_ENGLISH_WORDS = frozenset(
    "the and of to in for with from by as is are was were has have "
    "this these those which each that their they its between".split()
)


def _english(text: str) -> bool:
    words = _WORDS.findall(text.lower())
    clues = [word for word in words if word in _ENGLISH_WORDS]
    return (
        len(words) >= 8
        and len(set(clues)) >= 4
        and len(clues) * 5 >= len(words)
    )


def _infer_language(
    title: str, description: str
) -> Optional[InferredLanguage]:
    """Infer Chinese from Han share or English from Latin prose."""
    title = _TEXT_TOKEN.sub(_language_token, title)
    description = _TEXT_TOKEN.sub(_language_token, description)
    text = title + " " + description
    letters = [unicodedata.name(char, "") for char in text if char.isalpha()]
    han = sum(name.startswith("CJK ") for name in letters)
    latin = sum(name.startswith("LATIN ") for name in letters)
    chinese = sum(name.startswith("BOPOMOFO ") for name in letters)
    # Kana, Hangul and other scripts make the language ambiguous. A short
    # Latin acronym is fine in Chinese prose, but a separate English passage
    # can indicate bilingual metadata even when it is a small share overall.
    if han + latin + chinese != len(letters):
        return None
    if han >= 8 and han * 100 >= len(letters) * 85:
        if not (_english(title) or _english(description)):
            return "zho"
    if latin and latin == len(letters) and _english(text):
        return "eng"
    return None


def _resource_remarks(resources):
    for resource in resources:
        remarks = resource.get("remarks")
        if isinstance(remarks, str) and remarks:
            yield _clean_text(remarks, "remarks", {}, "resource.remarks")


def _language_text_key(text):
    return "".join(char for char in text if char.isalpha()).casefold()


def _language_sample(text):
    return _LANGUAGE_ORDINAL.sub(" ", _TEXT_TOKEN.sub(_language_token, text))


def _distinct_language_text(title, values):
    seen = {_language_text_key(title)}
    for value in values:
        value = _language_sample(value)
        letters = _language_text_key(value)
        if letters and letters not in seen:
            seen.add(letters)
            yield value


def _add_inferred_language(package, corpus):
    if package.get("language"):
        return
    title, notes = corpus["title"], corpus["notes"]
    inferred = _infer_language(title, notes)
    if inferred is None:
        values = (
            notes,
            corpus["remarks"],
            *(
                resource[field]
                for resource in corpus["resources"]
                for field in ("name", "description")
            ),
            *_resource_remarks(package.get("resources") or ()),
        )
        title = _language_sample(title)
        supplement = list(_distinct_language_text(title, values))
        inferred = _infer_language(title, " ".join(supplement))
        # Several short Han labels can all be shared by Chinese and Japanese.
        if inferred == "zho" and not any(
            _infer_language("", value) == "zho" for value in supplement
        ):
            return
    if inferred is not None:
        corpus["inferred_language"] = inferred


def normalize_package(
    package: Any,
    counters: MutableMapping[str, Any],
    *,
    shape_codes=None,
    verified_spatial=None,
    geometry_fallback_ids=None,
) -> tuple[str, str, dict[str, Any]]:
    dataset_id, slug, dataset_url = package_identity(package, counters)

    resources_raw = package.get("resources")
    if resources_raw is None:
        resources_raw = []
    if not isinstance(resources_raw, list):
        raise MetadataError("resources must be an array")
    if len(resources_raw) > MAX_RESOURCES:
        raise MetadataError(
            "dataset %s exceeds the resource limit" % dataset_id
        )
    resources = [
        _normalize_resource(item, counters, dataset_id)
        for item in resources_raw
    ]
    resources.sort(key=lambda item: (item["id"], item["url"], item["name"]))
    resource_ids = [item["id"] for item in resources if item["id"]]
    if len(set(resource_ids)) != len(resource_ids):
        raise MetadataError(
            "dataset %s has duplicate resource IDs" % dataset_id
        )

    organization_raw = package.get("organization")
    if organization_raw is None:
        organization_raw = {}
    if not isinstance(organization_raw, dict):
        raise MetadataError("organization must be an object or null")
    organization = {
        "id": _clean_text(
            organization_raw.get("id"),
            "organization",
            counters,
            "organization.id",
        ),
        "name": _clean_text(
            organization_raw.get("name"),
            "organization",
            counters,
            "organization.name",
        ),
        "title": _clean_text(
            organization_raw.get("title"),
            "organization",
            counters,
            "organization.title",
        ),
    }

    bbox = _normalize_bbox(package)
    temporal = _normalize_temporal(package, counters)
    _increment(counters, "bbox_%s" % bbox["status"])
    _increment(counters, "temporal_%s" % temporal["status"])

    corpus = {
        "schema_version": 2,
        "dataset_id": dataset_id,
        "name": slug,
        "url": dataset_url,
        "title": _clean_text(package.get("title"), "title", counters, "title"),
        "notes": _clean_text(package.get("notes"), "notes", counters, "notes"),
        "remarks": _clean_text(
            package.get("remarks"), "remarks", counters, "remarks"
        ),
        "process_step": _clean_text(
            package.get("process_step"),
            "process_step",
            counters,
            "process_step",
        ),
        "author": _clean_text(
            package.get("author"), "person", counters, "author"
        ),
        "maintainer": _clean_text(
            package.get("maintainer"), "person", counters, "maintainer"
        ),
        "organization": organization,
        "tags": _clean_named_list(package.get("tags"), "tags", counters),
        "groups": _clean_named_list(package.get("groups"), "groups", counters),
        "keywords": _clean_string_list(
            package.get("keywords"), "keywords", counters
        ),
        "language": _clean_string_list(
            package.get("language"), "language", counters
        ),
        "data_type": _clean_string_list(
            package.get("data_type"), "data_type", counters
        ),
        "license_id": _clean_text(
            package.get("license_id"), "license", counters, "license_id"
        ),
        "license_title": _clean_text(
            package.get("license_title"), "license", counters, "license_title"
        ),
        "temporal": temporal,
        "bbox": bbox,
        "resources": resources,
        "resource_count": len(resources),
        "resource_formats": sorted(
            {item["format"] for item in resources if item["format"]},
            key=lambda item: (item.casefold(), item),
        ),
        "metadata_created": _clean_text(
            package.get("metadata_created"),
            "date",
            counters,
            "metadata_created",
        ),
        "metadata_modified": _clean_text(
            package.get("metadata_modified"),
            "date",
            counters,
            "metadata_modified",
        ),
        "visibility": "public",
        "state": "active",
        "dataset_type": "dataset",
    }
    if inferred_regions := regions.infer_regions(
        corpus["title"], corpus["notes"]
    ):
        corpus["inferred_regions"] = inferred_regions
    _add_extent(
        package,
        corpus,
        counters,
        shape_codes,
        verified_spatial,
        geometry_fallback_ids,
    )
    _add_inferred_conditions(package, corpus, counters)
    _add_derived_coverage(corpus)
    return dataset_id, dataset_url, corpus


def _add_derived_coverage(corpus):
    if period := derived_coverage(corpus):
        corpus["derived_coverage"] = period


def _add_extent(
    package,
    corpus,
    counters,
    shape_codes,
    verified_spatial,
    geometry_fallback_ids,
):
    if not package.get("spatial"):
        verified_spatial = None
    extent, issues = verified_spatial or catalog_extent(
        package,
        corpus.get("inferred_regions", ()),
        shape_codes=shape_codes,
        on_budget_fallback=(
            None
            if geometry_fallback_ids is None
            else lambda: geometry_fallback_ids.append(corpus["dataset_id"])
        ),
    )
    corpus["extent"] = extent
    corpus["spatial_issues"] = issues
    _increment(counters, "extent_" + extent["provenance"])
    if "invalid_geometry" in issues:
        _increment(counters, "extent_invalid_geometry")


def _add_inferred_conditions(package, corpus, counters):
    _increment(counters, INFERRED_CONDITION_ROWS)
    _add_inferred_language(package, corpus)
    if corpus["extent"]["provenance"] == "unknown" and (
        county := regions.infer_county(
            corpus["title"],
            corpus["notes"],
            corpus["tags"] + corpus["keywords"],
        )
    ):
        corpus["inferred_county"] = county

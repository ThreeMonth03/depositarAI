"""Pure metadata validation shared by retrieval results and wire schemas."""

import hashlib
import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, NamedTuple
from urllib.parse import unquote, urlsplit

from depositarai.api.shared.catalog_limits import MAX_CARD_LANGUAGES
from depositarai.catalog.choices import Text
from depositarai.catalog.coverage import filename_periods
from depositarai.catalog.formats import decode_upload, file_urls, format_reason
from depositarai.catalog.licences import LICENCE, card_licence, licence_name
from depositarai.catalog.policy import MAX_CATALOG_LABEL, catalog_label
from depositarai.catalog.public_values import citation_text
from depositarai.catalog.query import MAX_TOP_K
from depositarai.catalog.resources import (
    MAX_COLUMN_TOTAL_CHARS,
    MAX_COLUMNS,
    MAX_INDEX_TEXT_CHARS,
    MAX_RESOURCE_NAME_CHARS,
    edition_labels,
)
from depositarai.catalog.search_terms import (
    catalog_comparison_key,
    subject_terms,
)
from depositarai.conditions.predicates import (
    date_bounds,
    project_time,
    queried_file_years,
    query_years,
    resource_formats,
)
from depositarai.serialization import canonical_json

# Keep these values aligned with the catalog normalization limits.
DISPLAY_STRING_LIMITS = {
    "notes": 32_768,
    "remarks": 32_768,
    "process_step": 32_768,
    "resource_name": 512,
    "resource_description": 16_384,
    "resource_url": 2_048,
    "list_item": 512,
}

MAX_CARD_PRESENTATION_BYTES = 10 * 1024
COVERAGE_KEYS = frozenset({"start", "end", "status"})
COVERAGE_SOURCES = ("metadata", "title")
MAX_SUMMARY_CHARS = 320
# A sealed dataset can carry 256 resource rows.
MAX_MISSING_LINKS = 256
MAX_MISSING_NAME_CHARS = 80
MAX_FILENAME_YEAR = 2099
MAX_FILENAME_YEARS = 150
MAX_MISSING_NAMES_CHARS = 1600
MAX_TURN_PRESENTATION_BYTES = MAX_TOP_K * MAX_CARD_PRESENTATION_BYTES
MAX_CITATION_TEXT = 512
MAX_CITATION_DOI = 256
MAX_TURN_CITATION_BYTES = MAX_TOP_K * (
    2 * MAX_CITATION_TEXT * 4 + MAX_CITATION_DOI + 64
)
MISSING_LINK = "此目錄未提供檔案連結"
SUMMARY_LABELS = {
    "remarks": ("摘自資料集備註", "From dataset remarks"),
    "process_step": ("摘自處理步驟", "From processing steps"),
    "resource_description": ("摘自資源說明", "From resource descriptions"),
    "archived_extract": ("摘自檔案內容", "From archived file contents"),
}
_EXTENSION = re.compile(r"\.[A-Za-z0-9]{2,5}$")
_AFTER_TITLE = re.compile(r"[\s_:-]+(?=\S)")
NO_LICENCE = Text("沒有標示授權", "No licence listed")
# A title can follow an angle-bracketed address. In a bare address keep
# balanced parentheses together, and never retry a run of ordinary text.
_DESTINATION = (
    r"\((?:<[^<>\n]++>(?:[ \t]++[^()\n]++)?"
    r"|(?:[^()<>\n]++|\([^()\n]*+\))++)\)"
)
_MARKDOWN_LINK = re.compile(
    rf"(?<!\\)(?P<image>!?)\[(?:!\[(?P<alt>[^\[\]\n]*+)\]{_DESTINATION}"
    rf"|(?P<label>[^\[\]\n]*+))\](?P<target>{_DESTINATION})"
)
_STRONG = re.compile(r"(\*\*|__)([^*_]{1,256})\1")


# A bare note such as [試辦](未核定:2025) has no sign of an address.
_ADDRESS = re.compile(r"[/.#?]\w|\([a-z][a-z0-9+.-]*:\w", re.IGNORECASE)


def _link_label(match: re.Match[str]) -> str:
    if not _ADDRESS.search(match["target"]):
        return match[0]
    alt = match["alt"]
    label = (alt if alt is not None else match["label"]).strip()
    if not label:
        return " " if match["image"] or alt is not None else match[0]
    if strong := _STRONG.fullmatch(label):
        label = strong[2]
    # Keep neighbouring Latin words and contact details apart.
    before = match.string[max(0, match.start() - 1) : match.start()]
    after = match.string[match.end() : match.end() + 1]
    if before.isascii() and before.isalnum() and label[0].isascii():
        label = " " + label
    if label[-1].isascii() and (
        after in {"+", "["} or after.isascii() and after.isalnum()
    ):
        label += " "
    return label


def link_labels(text: str) -> str:
    """Keep the labels of complete Markdown links in a reading copy."""
    return _MARKDOWN_LINK.sub(_link_label, text)


# Scan each scheme or email run from its start. A scheme can begin after
# leading digits or punctuation. Preserve that prefix and let an email
# starting there take precedence over the later scheme.
_LINK_OR_EMAIL = re.compile(
    r"(?i)(?:(?<![a-z0-9+.-])[a-z][a-z0-9+.-]*+://|www\.)\S++"
    r"|(?<![^\s@])[^\s@]++@[^\s@]++"
    r"|(?<![a-z0-9+.-])([0-9+.-]++)[a-z][a-z0-9+.-]*+://\S++"
)
# A short label such as 雨量: or "2. Air temperature:". A Chinese label has no
# space, and one can stand before it. An English one starts a line or sentence.
_LABEL_AT_END = re.compile(
    r"(?i)(?:(?:^|(?<=[\s.。;!?]))(?:\d{1,2}[.)、]\s*)?"
    r"(?=\S*[\u3400-\u9fff])[^\s.。;!?:]{1,10}"
    r"|(?:^|(?<=[\n.。;!?]))[^\S\n]*(?:\d{1,2}[.)、]\s*)?"
    r"[a-z0-9 ,/&'()-]{1,20}):\s*$"
)
_BOILERPLATE = frozenset(
    (
        "無",
        "無說明",
        "暫無說明",
        "未提供",
        "無資料",
        "na",
        "none",
        "null",
        "nodata",
        "nodescription",
        "notavailable",
        "tbd",
    )
)
_HAN_EDITION_DIGIT = "一二三四五六七八九十"
_EDITION_DIGITS = rf"[0-9{_HAN_EDITION_DIGIT}]++"
_EDITION_NUMBER = rf"{_EDITION_DIGITS}(?:\.\d++)*+"
# Skip whole unlabelled numbers so the search never retries their suffixes.
# Leave a decimal part next to Han digits to start a new candidate.
_EDITION = re.compile(
    r"(?P<label>"
    r"(?<![a-z0-9])(?:v(?:er(?:sion)?)?|rev(?:ision)?|ed(?:ition)?|release)"
    r"[-_. ]*+\d+(?:\.\d+)*[a-z]?(?![a-z0-9])|"
    rf"(?:第\s*+)?{_EDITION_NUMBER}(?:版|輯|期)|"
    r"(?:版本|版次)\s*+(?:[:：]\s*+)?\d++(?:\.\d++)*+"
    rf")|{_EDITION_DIGITS}(?:\.\d++(?![{_HAN_EDITION_DIGIT}]))*+"
)
_LANGUAGE_FIELD = b',"language":'
MAX_TURN_LANGUAGE_BYTES = MAX_TOP_K * (
    len(_LANGUAGE_FIELD)
    + 1  # Opening bracket. Each item includes quotes and a comma or bracket.
    + MAX_CARD_LANGUAGES * (4 * MAX_CATALOG_LABEL + 3)
)


def validate_published_languages(value: Any) -> list[str]:
    """Validate and copy publisher-supplied language labels for a card."""
    if (
        type(value) is not list
        or len(value) > MAX_CARD_LANGUAGES
        or not all(catalog_label(label) for label in value)
        or len(set(value)) != len(value)
    ):
        raise ValueError("invalid published languages")
    return list(value)


# The turn uses compact JSON. Each optional field needs its comma and
# quoted name, but the newline in a disk record costs nothing here.
# For example, ,"language":["中文"] adds 22 UTF-8 bytes.
def published_language_bytes(labels: list[str]) -> int:
    """Count the optional card field in the compact UTF-8 turn JSON."""
    if not labels:
        return 0
    return len(_LANGUAGE_FIELD) + len(canonical_json(labels)) - 1


def card_presentation_bytes(value: Mapping[str, Any] | None):
    """Count the optional presentation object in compact turn JSON."""
    if not value:
        return 0
    return len(b',"presentation":') + len(canonical_json(value)) - 1


def card_citation_bytes(value: Mapping[str, Any] | None):
    if not value:
        return 0
    return len(b',"citation":') + len(canonical_json(value)) - 1


def bounded_text(value: Any, maximum: int) -> bool:
    # 中文 fits a limit of two characters even though UTF-8 needs six bytes.
    if type(value) is not str or len(value) > maximum:
        return False
    try:
        encoded = value.encode("utf-8", "strict")
    except UnicodeError:
        return False
    return (
        encoded.decode("utf-8", "strict") == value
        and unicodedata.normalize("NFKC", value) == value
        and not any(
            unicodedata.category(character) in {"Cc", "Cf", "Cs"}
            for character in value
        )
    )


def _valid_excerpt(value: object):
    return bool(value) and bounded_text(value, MAX_SUMMARY_CHARS)


def _valid_summary(value: object):
    return (
        type(value) is dict
        and set(value) == {"source", "text"}
        and type(value["source"]) is str
        and value["source"] in SUMMARY_LABELS
        and _valid_excerpt(value["text"])
    )


def _valid_file_descriptions(value: object):
    return (
        type(value) is list
        and 1 <= len(value) <= 2
        and all(
            type(item) is dict
            and set(item) == {"name", "text"}
            and bool(item["name"])
            and bounded_text(item["name"], MAX_RESOURCE_NAME_CHARS)
            and _valid_excerpt(item["text"])
            for item in value
        )
        and len({catalog_comparison_key(item["text"]) for item in value})
        == len(value)
    )


def _valid_years(value: object):
    return (
        type(value) is list
        and 1 <= len(value) <= MAX_FILENAME_YEARS
        and all(
            type(year) is int and 1950 <= year <= MAX_FILENAME_YEAR
            for year in value
        )
        and value == sorted(set(value))
    )


def _valid_file_names(value: object):
    return (
        type(value) is list
        and 1 <= len(value) <= 2
        and all(
            isinstance(name, str)
            and name.strip()
            and len(name) <= MAX_RESOURCE_NAME_CHARS
            for name in value
        )
    )


def _valid_missing_links(value: object):
    return (
        type(value) is list
        and 1 <= len(value) <= MAX_MISSING_LINKS
        and all(bounded_text(name, MAX_MISSING_NAME_CHARS) for name in value)
        and sum(map(len, value)) <= MAX_MISSING_NAMES_CHARS
    )


def _valid_duplicate_key(value: object):
    return type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value)


PRESENTATION_FIELDS = {
    "summary": (_valid_summary, dict),
    "file_descriptions": (_valid_file_descriptions, list),
    "file_names": (_valid_file_names, list),
    "process_step": (_valid_excerpt, str),
    "filename_years": (_valid_years, list),
    "missing_links": (_valid_missing_links, list),
    "duplicate_key": (_valid_duplicate_key, str),
}


def validate_card_presentation(value: object):
    """Check and copy the optional data carried by a result card."""
    if (
        type(value) is not dict
        or value.keys() - PRESENTATION_FIELDS.keys()
        or {"summary", "file_descriptions"} <= value.keys()
    ):
        raise ValueError("invalid card presentation")
    copy = {}
    for key, item in value.items():
        validate, constructor = PRESENTATION_FIELDS[key]
        if not validate(item):
            raise ValueError("invalid card presentation")
        copy[key] = (
            [dict(entry) for entry in item]
            if key == "file_descriptions"
            else constructor(item)
        )
    if card_presentation_bytes(copy) > MAX_CARD_PRESENTATION_BYTES:
        raise ValueError("card presentation exceeds its byte budget")
    return copy


def _display_text(value: object, maximum: int):
    if not isinstance(value, str) or len(value) > maximum:
        return ""
    text = _LINK_OR_EMAIL.sub(r"\1 ", unicodedata.normalize("NFKC", value))
    return " ".join(
        "".join(
            " " if unicodedata.category(char).startswith("C") else char
            for char in text
        ).split()
    )


def _independent_text(
    value: object, maximum: int, *labels: str, minimum: int = 1
):
    if isinstance(value, str) and len(value) <= maximum:
        value = link_labels(value)
    text = _display_text(value, maximum)
    key = catalog_comparison_key(text)
    if (
        len(key) < minimum
        or key in _BOILERPLATE
        or any(key == catalog_comparison_key(label) for label in labels)
    ):
        return ""
    return text


def _ellipsize(text: str, limit: int):
    return text if len(text) <= limit else text[: limit - 3].rstrip() + "..."


# Only direct statements about a row in this file count. Keep the whole
# sentence, including its punctuation, and decline competing statements.
_ROW_SENTENCE = re.compile(
    r"(?i)(?:(?:each|every|one) row (?:represents|is|contains) "
    r"|one row per |每(?:一)?列(?:代表|表示|是|為|記錄))"
    r"[^。.!?！？;；]+[。.]"
)
_ROW_UNCERTAIN = re.compile(
    r"(?i)\b(?:may|might|could|or|usually|typically|if|not)\b|"
    r"可能|或|通常|不一定|若|如果"
)


def _one_row(description: str) -> str:
    sentence = ""
    for part in re.split(r"(?<=[。！？])|(?<=[.!?])\s+", description):
        part = part.strip()
        if not _ROW_SENTENCE.fullmatch(part):
            continue
        if (
            sentence
            or _ROW_UNCERTAIN.search(part)
            or len(part) > MAX_SUMMARY_CHARS
            or _display_text(part, MAX_SUMMARY_CHARS) != part
        ):
            return ""
        sentence = part
    return sentence


def add_row_descriptions(
    contexts: Sequence[dict[str, Any]], files: Sequence[Mapping[str, Any]]
) -> None:
    """Attach only the description of the file with this resource ID."""
    descriptions = {file["id"]: file["description"] for file in files}
    for context in contexts:
        if context["format"] == "CSV" and (
            sentence := _one_row(descriptions.get(context["resource_id"], ""))
        ):
            context["one_row"] = sentence


def _names_period(
    file: Mapping[str, Any],
    modified: str | None,
    interval: tuple[int, int] | None,
):
    # A preview's URL is a landing page ending in a UUID, not a filename.
    return bool(interval) and file_matches_period(
        {"name": file["name"]}, modified, interval
    )


def period_links(
    contexts: Sequence[Mapping[str, Any]],
    modified: str | None,
    interval: tuple[int, int],
):
    """Link the previews of the requested years, which a page shows first.

    The previews themselves stay in the order of their IDs. A page that was
    opened before a release refuses any other order.
    """
    return [
        {field: file[field] for field in ("name", "format", "url")}
        for file in contexts
        if _names_period(file, modified, interval)
    ]


def _archived_extract(
    contexts: Sequence[Mapping[str, Any]],
    modified: str | None,
    interval: tuple[int, int] | None,
):
    contexts = sorted(
        contexts,
        key=lambda file: _names_period(file, modified, interval),
        reverse=True,
    )
    for entry in contexts:
        text = _display_text(
            "、".join(entry["columns"]),
            MAX_COLUMN_TOTAL_CHARS + MAX_COLUMNS - 1,
        )
        if text:
            return text
    for entry in contexts:
        if text := _display_text(entry["excerpt"], MAX_INDEX_TEXT_CHARS):
            return text
    return ""


def _without_link_labels(text: str):
    """Drop each label that has only a link behind it.

    The card shows no links, so 雨量: https://… would leave a bare 雨量:.
    """
    text = unicodedata.normalize("NFKC", text)
    parts: list[str] = []
    end = 0
    for link in _LINK_OR_EMAIL.finditer(text):
        parts += _LABEL_AT_END.sub(" ", text[end : link.start()]), link[0]
        end = link.end()
    return "".join(parts) + text[end:]


def _process_step(document: Mapping[str, Any], metadata: Mapping[str, Any]):
    return _independent_text(
        _without_link_labels(metadata.get("process_step") or ""),
        DISPLAY_STRING_LIMITS["process_step"],
        document["title"],
    )


def _file_description(file: Mapping[str, Any], title: str):
    name = _display_text(
        file["name"] or file.get("file_name"),
        DISPLAY_STRING_LIMITS["resource_name"],
    )
    if not name:
        return None
    text = _independent_text(
        file["description"],
        DISPLAY_STRING_LIMITS["resource_description"],
        title,
        name,
        minimum=5,
    )
    if text:
        return name, text
    return None


def first_format_match(
    metadata: Mapping[str, Any],
    files: Sequence[Mapping[str, Any]],
    wanted: set[str],
):
    """Stop at the first positive match, even when it needs no explanation."""
    for entry, file in zip(metadata.get("resource_evidence", ()), files):
        if wanted.isdisjoint(resource_formats(entry)[0]):
            continue
        if reason := format_reason(entry):
            name = _display_text(
                file.get("file_name") or file["name"],
                DISPLAY_STRING_LIMITS["resource_name"],
            )
            name = _ellipsize(citation_text(name), MAX_RESOURCE_NAME_CHARS)
            return {"name": name, **reason}
        break
    return None


def _file_descriptions(
    title: str,
    metadata: Mapping[str, Any],
    topic: str,
    wanted_formats: set[str],
    evidence: Sequence[Mapping[str, Any]],
    modified: str | None,
    interval: tuple[int, int] | None,
):
    terms = subject_terms(topic)
    repeated = set(metadata.get("repeated_descriptions", ()))
    ranked = []
    for index, file in enumerate(metadata.get("resources", ())):
        if index in repeated or not (pair := _file_description(file, title)):
            continue
        name, text = pair
        formats = (
            resource_formats(evidence[index])[0]
            if index < len(evidence)
            else {file.get("format", "").upper()}
        )
        matches = terms & subject_terms(f"{name} {text}")
        order = (
            not wanted_formats & formats,
            not matches,
            not file_matches_period(file, modified, interval),
            file.get("id", ""),
        )
        ranked.append((order, name, text))

    shown: dict[str, dict[str, str]] = {}
    for _, name, text in sorted(ranked):
        excerpt = _ellipsize(text, MAX_SUMMARY_CHARS)
        shown.setdefault(
            catalog_comparison_key(excerpt),
            {
                "name": _ellipsize(name, MAX_RESOURCE_NAME_CHARS),
                "text": excerpt,
            },
        )
        if len(shown) == 2:
            break
    return list(shown.values())


def _file_names(title: str, metadata: Mapping[str, Any], topic: str):
    """Name up to two files that say more than the title."""
    subject = subject_terms(topic)
    known = subject_terms(title)
    ranked: dict[str, tuple[bool, int]] = {}
    for file in metadata.get("resources", ()):
        whole = " ".join(unicodedata.normalize("NFKC", file["name"]).split())
        name = citation_text(
            _display_text(file["name"], MAX_RESOURCE_NAME_CHARS)
        )
        # A name that lost a link or a contact isn't a whole name.
        if not name or name != whole or "removed]" in name:
            continue
        words = subject_terms(_EXTENSION.sub("", name))
        if (added := len(words - known)) < 2:
            continue
        # Many files begin with the title, which the card shows above.
        rest = name.removeprefix(title)
        if rest != name and (gap := _AFTER_TITLE.match(rest)):
            name = rest[gap.end() :]
        ranked.setdefault(name, (not subject & words, -added))
    return sorted(ranked, key=ranked.__getitem__)[:2]


def publisher_remarks(
    document: Mapping[str, Any], metadata: Mapping[str, Any]
):
    """Return the card's remarks, or None when the notes take precedence."""
    title = document["title"]
    if _independent_text(
        document["notes"], DISPLAY_STRING_LIMITS["notes"], title
    ):
        return None
    remarks = _independent_text(
        metadata.get("remarks"), DISPLAY_STRING_LIMITS["remarks"], title
    )
    return _ellipsize(remarks, MAX_SUMMARY_CHARS)


def fallback(
    document: Mapping[str, Any],
    metadata: Mapping[str, Any],
    process: str | None = None,
    *,
    topic: str,
    wanted_formats: set[str],
    evidence: Sequence[Mapping[str, Any]],
    interval: tuple[int, int] | None = None,
):
    """Choose the first source, keeping file names beside their text."""
    title = document["title"]
    remarks = publisher_remarks(document, metadata)
    if remarks is None:
        return {}
    if process is None:
        process = _process_step(document, metadata)
    if remarks:
        source, text = "remarks", remarks
    elif process:
        source, text = "process_step", process
    elif files := _file_descriptions(
        title,
        metadata,
        topic,
        wanted_formats,
        evidence,
        document.get("metadata_modified"),
        interval,
    ):
        return {"file_descriptions": files}
    else:
        source = "archived_extract"
        text = _archived_extract(
            document["resource_context"],
            document.get("metadata_modified"),
            interval,
        )
    if text:
        return {
            "summary": {
                "source": source,
                "text": _ellipsize(text, MAX_SUMMARY_CHARS),
            }
        }
    names = _file_names(title, metadata, topic)
    return {"file_names": names} if names else {}


def _basename(url: str, uploads: set[str]):
    try:
        path = urlsplit(url).path
    except ValueError:
        return ""
    segment = path.rsplit("/", 1)[-1]
    return decode_upload(segment) if segment in uploads else unquote(segment)


def _filenames(
    resources: Sequence[Mapping[str, Any]], urls: Sequence[str] = ()
):
    names = (
        name
        for resource in resources
        for name in (resource["name"], resource.get("file_name"))
        if isinstance(name, str)
        and 0 < len(name) <= DISPLAY_STRING_LIMITS["resource_name"]
    )
    uploads = {resource.get("upload_segment", "") for resource in resources}
    basenames = (_basename(url, uploads) for url in urls)
    return [
        unicodedata.normalize("NFKC", name)
        for name in (*names, *basenames)
        if name
    ]


def _filename_years(names: list[str], modified: str | None):
    # The card lists only named years, even for a range.
    years = {
        year
        for span in filename_periods(names, modified or "2098")
        for year in span
    }
    return sorted(year for year in years if year <= MAX_FILENAME_YEAR)


def file_matches_period(
    file: Mapping[str, Any],
    modified: str | None,
    interval: tuple[int, int] | None,
):
    """Break ties by overlap with a file's named years, never by its age."""
    if not interval:
        return False
    first, last = query_years(*interval)
    names = _filenames([file], file_urls(file))
    return any(
        start <= last and first <= min(end, MAX_FILENAME_YEAR)
        for start, end in filename_periods(names, modified or "2098")
    )


def _editions(
    document: Mapping[str, Any],
    metadata: Mapping[str, Any],
    resources: Sequence[Mapping[str, Any]],
    names: Sequence[str],
):
    title = unicodedata.normalize("NFKC", document["title"])
    markers = (
        match["label"]
        for text in (title, *names)
        for match in _EDITION.finditer(text.casefold())
        if match["label"] is not None
    )
    return edition_labels(
        (
            *metadata.get("edition", ()),
            *(item for row in resources for item in row.get("edition", ())),
            *markers,
        )
    )


def separate_copies(
    cards: Iterable[tuple[int, Mapping[str, Any] | None]],
    seen_keys: set[str],
) -> tuple[list[int], list[int]]:
    """Split cards into representatives and copies, updating seen_keys.

    A card without a key always stands alone. Retrieval starts fresh for
    each relevance and condition group. The website carries keys forward
    so a copy of a relevant card follows distinct weaker cards.
    """
    representatives, copies = [], []
    for index, presentation in cards:
        key = (presentation or {}).get("duplicate_key")
        if key and key in seen_keys:
            copies.append(index)
        else:
            representatives.append(index)
            if key:
                seen_keys.add(key)
    return representatives, copies


def _duplicate_key(
    document: Mapping[str, Any],
    metadata: Mapping[str, Any],
    coverage: Mapping[str, Any],
    urls: Sequence[str],
    names: Sequence[str],
    years: Sequence[int],
):
    title = catalog_comparison_key(document["title"])
    publisher = document["organization_id"]
    if not urls or not title or not publisher:
        return None
    editions = _editions(document, metadata, metadata["resources"], names)
    identity = (
        title,
        publisher,
        urls,
        coverage["start"],
        coverage["end"],
        years,
        editions,
    )
    return hashlib.sha256(canonical_json(identity)).hexdigest()


class CardTime(NamedTuple):
    interval: tuple[int, int] | None
    outside_coverage: Sequence[int]


def card_time(projected: Mapping[str, Any], interval: tuple[int, int] | None):
    if interval is None:
        return CardTime(None, [])
    outside = [
        year
        for year in queried_file_years(projected, interval)
        if 1950 <= year <= MAX_FILENAME_YEAR
    ]
    return CardTime(interval, outside)


def card_presentation(
    document: Mapping[str, Any],
    metadata: Mapping[str, Any],
    coverage: Mapping[str, Any],
    *,
    topic: str = "",
    wanted_formats: set[str] | None = None,
    evidence: Sequence[Mapping[str, Any]] = (),
    time: CardTime | None = None,
):
    """Project display evidence without changing published or ranked fields."""
    time = time or CardTime(None, ())
    resources = metadata["resources"]
    resource_urls = [file_urls(resource) for resource in resources]
    urls = sorted({url for links in resource_urls for url in links})
    names = _filenames(resources, urls)
    years = _filename_years(names, document["metadata_modified"])
    missing = [
        resource
        for resource, links in zip(resources, resource_urls, strict=True)
        if not links
    ]
    # Keep one list entry per resource. An unnamed one is empty. Bound the
    # list's text budget independently of a dataset's resource count.
    name_limit = min(
        MAX_MISSING_NAME_CHARS, MAX_MISSING_NAMES_CHARS // max(1, len(missing))
    )
    missing_links = [
        _ellipsize(
            _display_text(row["name"], DISPLAY_STRING_LIMITS["resource_name"]),
            name_limit,
        )
        for row in missing
    ]
    process = _process_step(document, metadata)
    derived: dict[str, Any] = fallback(
        document,
        metadata,
        process,
        topic=topic,
        wanted_formats=wanted_formats or set(),
        evidence=evidence,
        interval=time.interval,
    )
    summary = derived.get("summary")
    if process:
        process = _ellipsize(process, MAX_SUMMARY_CHARS)
        shown = summary["text"] if summary else document["notes"]
        if catalog_comparison_key(process) == catalog_comparison_key(shown):
            process = ""
    fields = {
        **derived,
        "process_step": process,
        "filename_years": (
            years
            if coverage["status"] == "absent"
            else list(time.outside_coverage)
        ),
        "missing_links": missing_links,
        "duplicate_key": _duplicate_key(
            document, metadata, coverage, urls, names, years
        ),
    }
    fields = {key: item for key, item in fields.items() if item}
    if files := fields.get("file_descriptions"):
        while (
            files
            and card_presentation_bytes(fields) > MAX_CARD_PRESENTATION_BYTES
        ):
            files.pop()
        if not files:
            del fields["file_descriptions"]
    return fields


def coverage_status(start: Any, end: Any) -> str:
    """Return the status two coverage endpoints have on a card."""
    known = sum(side is not None for side in (start, end))
    try:
        low = date_bounds(start) if start is not None else None
        high = date_bounds(end) if end is not None else None
    except ValueError:
        return "invalid"
    if low is not None and high is not None and low[0] > high[1]:
        return "invalid"
    return ("absent", "partial", "complete")[known]


def card_coverage(
    document: Mapping[str, Any], *, projected: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """Return the coverage a card shows for one dataset's condition metadata.

    It is the declared coverage or, when the condition check used it, the
    period the title names; ``source`` says which. It is never a
    publication or query date.
    """
    source = (projected or project_time(document))["time_source"]
    dates = document["title_coverage" if source == "title" else "temporal"]
    start, end = dates["start"], dates["end"]
    return {
        "start": start,
        "end": end,
        "status": coverage_status(start, end),
        "source": source,
    }


def licence_line(
    document: Mapping[str, Any], metadata: Mapping[str, Any]
) -> Text:
    """Say in both languages, for an answer, what the card says of it."""
    licence = card_licence(document, metadata)
    if licence is None:
        return NO_LICENCE
    name = licence_name(licence)
    zh, en = LICENCE.label
    return Text(f"{zh} — {name.zh}", f"{en} — {name.en}")


def validate_card_licence(value: Any) -> dict[str, str] | None:
    """Validate and copy the licence of a card."""
    if value is None:
        return None
    if type(value) is not dict or len(value) != 1:
        raise ValueError("invalid card licence")
    ((kind, text),) = value.items()
    if (
        kind not in ("id", "text")
        or not text
        or not bounded_text(text, MAX_CATALOG_LABEL)
        or (kind == "id" and text not in LICENCE.value_labels)
    ):
        raise ValueError("invalid card licence")
    return {kind: text}


def validate_temporal_coverage(value: Any) -> dict[str, Any]:
    """Validate shown coverage without
    borrowing publication or query dates.

    ``source`` is optional for older captures, where it is the metadata;
    a title's period is always complete.
    """
    if type(value) is not dict or set(value) - {"source"} != COVERAGE_KEYS:
        raise ValueError("invalid temporal coverage")
    source = value.get("source", "metadata")
    if (
        type(source) is not str
        or source not in COVERAGE_SOURCES
        or (source == "title" and value["status"] != "complete")
    ):
        raise ValueError("invalid temporal coverage source")
    if any(
        endpoint is not None
        and (not bounded_text(endpoint, 128) or not endpoint)
        for endpoint in (value["start"], value["end"])
    ):
        raise ValueError("invalid temporal coverage endpoint")
    if type(value["status"]) is not str or value["status"] != coverage_status(
        value["start"], value["end"]
    ):
        raise ValueError("inconsistent temporal coverage status")
    return dict(value)

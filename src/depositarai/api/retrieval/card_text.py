"""Choose and clean the text shown on a dataset card."""

import re
import unicodedata
from collections.abc import Mapping, Sequence
from typing import Any

from depositarai.catalog.formats import format_reason
from depositarai.catalog.public_values import between_contacts, citation_text
from depositarai.catalog.resources import (
    MAX_COLUMN_TOTAL_CHARS,
    MAX_COLUMNS,
    MAX_EXCERPT_CHARS,
    MAX_INDEX_TEXT_CHARS,
    MAX_RESOURCE_NAME_CHARS,
    MAX_ROW_CHARS,
    resource_text,
)
from depositarai.catalog.search_terms import (
    catalog_comparison_key,
    subject_terms,
)
from depositarai.catalog.shortening import cut_text
from depositarai.conditions.predicates import resource_formats

from .card_fields import (
    DISPLAY_STRING_LIMITS,
    MAX_FILES_IN_SUMMARY,
    MAX_SUMMARY_CHARS,
)
from .file_years import _names_period, file_matches_period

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
    return text if len(text) <= limit else cut_text(text, limit - 3) + "..."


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
        try:
            resource_text(part, MAX_ROW_CHARS, required=True)
        except ValueError:
            return ""
        if (
            sentence
            or _ROW_UNCERTAIN.search(part)
            or _display_text(part, MAX_ROW_CHARS) != part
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


def shown_excerpt(text: str):
    """Return the stored start of a PDF, with a gap for each contact."""
    cut = len(text) == MAX_EXCERPT_CHARS
    text = "...".join(between_contacts(text))
    if not cut:
        return text
    # The catalog can have cut a phone number, which nothing recognizes then.
    # With this mark, each number at the end goes.
    text = cut_text(text, min(len(text), MAX_EXCERPT_CHARS) - 3)
    return "...".join(between_contacts(text + " ...[truncated]"))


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
        excerpt = shown_excerpt(entry["excerpt"])
        if text := _display_text(excerpt, MAX_INDEX_TEXT_CHARS):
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
        if len(shown) == MAX_FILES_IN_SUMMARY:
            break
    return list(shown.values())


_EXTENSION = re.compile(r"\.[A-Za-z0-9]{2,5}$")
# "Rainfall 2019 - 2020" goes on with the years of the title "Rainfall 2019".
_AFTER_TITLE = re.compile(r"(?!(?<=\d)[\s_:-]+\d)[\s_:-]+(?=\S)")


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
        if name.startswith(title) and (
            gap := _AFTER_TITLE.match(name, len(title))
        ):
            name = name[gap.end() :]
        ranked.setdefault(name, (not subject & words, -added))
    return sorted(ranked, key=ranked.__getitem__)[:MAX_FILES_IN_SUMMARY]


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

"""Resolve a spelling only when its title selects one organization."""

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from .formats import _ALIASES, EXTENSION_FORMATS, canonical_format
from .language import ENGLISH_WORDS
from .licences import LICENCE
from .names import format_names, language_names
from .policy import catalog_label
from .query import HAN
from .regions import is_place_name, with_traditional_names
from .search_terms import column_words, search_terms

_PAIRED = re.compile(r"(.+?)\s*\(([^()]+)\)")
_BILINGUAL = re.compile(rf"({HAN.pattern}+)\s+([A-Za-z][A-Za-z .&'-]*)")
_YEAR = re.compile(r"(?:民國\s*)?\d{1,4}\s*(?:年度?)?")
# A title is a subject, too, if this many other publishers write about it.
_MIN_WRITERS = 3
_LANGUAGES = language_names()
_FORMAT_NAMES = format_names({*EXTENSION_FORMATS.values(), *_ALIASES.values()})
_LICENCES = {
    *LICENCE.value_labels,
    *(word.lower().replace("-", " ") for word in LICENCE.words),
}


@dataclass(frozen=True)
class PublisherNames:
    # Empty values stop a shorter name from winning a collision.
    by_name: Mapping[str, tuple[str, ...]]
    with_second_spelling: int
    collisions: int
    # The full titles that are also a subject of several other publishers.
    subjects: frozenset[str] = frozenset()


def publisher_key(name: str):
    return with_traditional_names(name).replace("臺", "台").lower()


def _supported_short_name(long: str, short: str):
    if HAN.search(long):
        return True
    if not re.fullmatch("[A-Za-z]+", short):
        return False
    # Walk back to the shortest expansion. The first letter must begin
    # a word, even if a later letter comes from inside one.
    text = long.lower()
    end = len(text)
    for letter in reversed(short.lower()[1:]):
        end = text.rfind(letter, 0, end)
        if end < 0:
            return False
    return bool(re.search(rf"\b{short[0].lower()}", text[:end]))


def _spellings(title: str):
    yield title
    for suffix in ("股份有限公司", "有限公司"):
        if title.endswith(suffix):
            if short := title.removesuffix(suffix).rstrip():
                yield short
            break
    if pair := _BILINGUAL.fullmatch(title):
        yield from pair.groups()
    elif pair := _PAIRED.fullmatch(title):
        long, short = (part.strip() for part in pair.groups())
        if short and _supported_short_name(long, short):
            yield long
            yield short


def _topics(records: Iterable[Mapping[str, Any]], titles: Mapping[str, str]):
    """Find the subjects, and each title that several others write about."""
    # A standalone word used as a subject is unsafe even after a verb.
    # Use the catalog's own keywords and title tokens, plus function words.
    words: set[str] = set(ENGLISH_WORDS)
    writers: dict[str, set[tuple[str, ...]]] = defaultdict(set)
    for forms in (*_FORMAT_NAMES.values(), *_LANGUAGES.values()):
        words.update(publisher_key(form) for form in forms)
    for record in records:
        subjects: set[str] = set()
        for text in (record.get("title", ""), *record.get("keywords", ())):
            topic = publisher_key(text)
            subjects.add(topic)
            subjects.update(search_terms(topic))
            subjects.update(column_words(topic))
        writer = tuple(record.get("publisher", ()))
        for word in titles.keys() & subjects:
            if writer and titles[word] not in writer:
                writers[titles[word]].add(writer)
        words.update(subjects)
        words.update(
            publisher_key(w) for w in record.get("resource_formats", ())
        )
        words.update(publisher_key(w) for w in record.get("licence", ()))
    shared = {
        title
        for title, others in writers.items()
        if len(others) >= _MIN_WRITERS
    }
    return words, frozenset(shared)


def _usable(name: str, topics: set[str]):
    return (
        name not in topics
        and name not in _LICENCES
        and name.replace("-", " ") not in _LICENCES
        and not _YEAR.fullmatch(name)
        and not canonical_format(name)
        and not is_place_name(name)
    )


def _owners(
    documents: Iterable[Mapping[str, Any]],
    records: Mapping[str, Mapping[str, Any]],
):
    owners: dict[str, set[str]] = defaultdict(set)
    titles: dict[str, set[str]] = defaultdict(set)
    for row in documents:
        labels = records[row["dataset_id"]].get("publisher", ()) or ("",)
        for title in labels:
            owners[title].add(row["organization_id"])
            slug = row.get("organization_name")
            if isinstance(slug, str) and catalog_label(slug):
                titles[publisher_key(slug)].add(title)
    for title in owners:
        if not title:
            continue
        for name in _spellings(title):
            titles[publisher_key(name)].add(title)
    return owners, titles


def publisher_names(
    documents: Iterable[Mapping[str, Any]],
    records: Mapping[str, Mapping[str, Any]],
):
    owners, titles = _owners(documents, records)
    if not titles:
        return PublisherNames(MappingProxyType({}), 0, 0)
    full = {publisher_key(title): title for title in owners if title}
    topics, subjects = _topics(records.values(), full)
    names = {}
    additional = set()
    collisions = 0
    for name, labels in titles.items():
        ids = set().union(*(owners[label] for label in labels))
        names[name] = ()
        if len(ids - {""}) > 1:
            collisions += 1
        if len(labels) != 1 or len(ids) != 1 or "" in ids:
            continue
        (label,) = labels
        is_title = name == publisher_key(label)
        if is_title or _usable(name, topics):
            names[name] = (label,)
            if not is_title:
                additional.update(ids)
    return PublisherNames(
        MappingProxyType(names), len(additional), collisions, subjects
    )


def names_from_labels(labels: Iterable[str]):
    """Offline examples supply only titles, each standing for one publisher."""
    titles = {title for title in labels if catalog_label(title)}
    return publisher_names(
        ({"dataset_id": title, "organization_id": title} for title in titles),
        {title: {"publisher": (title,)} for title in titles},
    ).by_name

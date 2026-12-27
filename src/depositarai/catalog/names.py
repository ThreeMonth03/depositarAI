"""Read question words once when each reader loads."""

import re
import unicodedata
from collections.abc import Collection, Iterable
from functools import cache
from pathlib import Path

import tomllib

from .policy import INFERRED_LANGUAGES

WORDS = Path(__file__).parents[1] / "words"


def one_of(names: Iterable[str]) -> str:
    """Match one of the names, the longest first.

    A character is compared with the initials once. Without them, a scan
    would try every name at each character.
    """
    groups = {}
    for name in sorted(names, key=lambda name: (-len(name), name)):
        groups.setdefault(re.escape(name[0]), []).append(re.escape(name[1:]))
    if not groups:
        return "(?!)"
    alternatives = "|".join(
        first + "(?:" + "|".join(suffixes) + ")"
        for first, suffixes in groups.items()
    )
    return "(?=[" + "".join(groups) + "])(?:" + alternatives + ")"


def _entries(path: Path, allowed: Collection[str]):
    try:
        tables = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"{path}: {exc}") from exc
    if not tables:
        raise ValueError(f"{path}: expected a table of names")

    for key, table in tables.items():
        source = f"{path}: [{key}]"
        values = tuple(key.split())
        if not values or any(value not in allowed for value in values):
            raise ValueError(f"{source} unknown value")
        if not isinstance(table, dict) or not table.keys() - {"match", "miss"}:
            raise ValueError(f"{source} expected names")
        table.pop("match", None)
        table.pop("miss", None)
        if key == "notice":
            values = ()
        for kind, words in table.items():
            yield f"{source} {kind}:", kind, words, values


def _names(location: str, words: object, seen: set[str]):
    if not isinstance(words, list) or not words:
        raise ValueError(f"{location} expected a list of names")
    for word in words:
        if not isinstance(word, str) or not word.strip():
            raise ValueError(f"{location} expected a name")
        normalized = unicodedata.normalize("NFKC", word)
        token = re.sub(r"[\s-]+", " ", normalized.casefold())
        if token in seen:
            raise ValueError(f"{location} duplicate name")
        seen.add(token)
        yield word


def read_names(
    field: str,
    allowed: Collection[str],
    *kinds: str,
    reserved: Collection[str] = (),
    optional: bool = False,
):
    """Group names by kind and map each to its values, empty for a notice."""
    result = {kind: {} for kind in kinds or ("names",)}
    seen = {word.casefold() for word in reserved}

    for path in sorted(WORDS.glob(f"*/{field}.toml")):
        for location, kind, words, values in _entries(path, allowed):
            if kind not in result:
                raise ValueError(f"{location} unknown name kind")
            for word in _names(location, words, seen):
                result[kind][word] = values

    if not optional and not any(result.values()):
        raise ValueError(f"{WORDS}/{field}.toml: expected names")
    return result


def format_names(allowed: Collection[str]):
    return read_names(
        "format",
        allowed,
        "bare",
        "names",
        "office",
        "literal",
        "spreadsheet",
        "editable",
        "mixed",
        reserved=allowed,
        optional=True,
    )


@cache
def language_names():
    return read_names(
        "language",
        {*INFERRED_LANGUAGES, "notice"},
        "prefix",
        "writing",
        "label",
        "names",
        "standalone",
        optional=True,
    )

"""Read question words once when each reader loads."""

import re
import unicodedata
from collections.abc import Callable, Collection, Iterable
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


def word_lines(path: Path):
    """Yield numbered data lines, skipping comments and blank lines."""
    for line, text in enumerate(
        path.read_text(encoding="utf-8").splitlines(), 1
    ):
        if text.strip() and not text.lstrip().startswith("#"):
            yield f"{path.parent.name}/{path.name}, line {line}:", text


def territories(language: str = "*"):
    """Yield countries other than Taiwan, and a few cities and continents."""
    for path in sorted(WORDS.glob(f"{language}/territories.txt")):
        for source, line in word_lines(path):
            for name in line.split("|"):
                if not name.strip():
                    raise ValueError(f"{source} expected a name between bars")
                yield name


def _values(path: Path, source: str, key: str, allowed: Collection[str]):
    values = tuple(key.split())
    if not values or any(value not in allowed for value in values):
        raise ValueError(f"{source} unknown value, expected a supported key")
    if len(set(values)) != len(values):
        raise ValueError(f"{source} expected distinct values")
    if path.stem == "season":
        if len(values) != 2:
            raise ValueError(f"{source} expected two months")
    elif len(values) != 1 and path.stem not in {"county", "licence", "format"}:
        raise ValueError(f"{source} expected one value")
    return () if key == "notice" else values


def _entries(path: Path, allowed: Collection[str]):
    name = f"{path.parent.name}/{path.name}"
    text = path.read_text(encoding="utf-8")
    try:
        tables = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"{name}: expected TOML, {exc}") from exc
    if not tables:
        raise ValueError(f"{name}, line 1: expected a table of names")

    lines = text.splitlines()
    headers = iter(
        line
        for line, row in enumerate(lines, 1)
        if re.match(r"^\s*\[[^\[]+\]\s*(?:#.*)?$", row)
    )
    for key, table in tables.items():
        line = next(headers, 1)
        source = f"{name}, line {line}: [{key}]"
        values = _values(path, source, key, allowed)
        if not isinstance(table, dict) or not table.keys() - {"match", "miss"}:
            raise ValueError(f"{source} expected names")
        yield from _table_names(path, lines, line, key, table, values)


def _table_names(
    path: Path,
    lines: list[str],
    line: int,
    key: str,
    table: dict[str, object],
    values: tuple[str, ...],
):
    for kind, words in table.items():
        number = _assignment(lines, line, kind)
        location = (
            f"{path.parent.name}/{path.name}, line {number}: [{key}] {kind}:"
        )
        if kind in {"match", "miss"}:
            if not isinstance(words, str) or not words.strip():
                raise ValueError(f"{location} expected a question")
            continue
        if path.stem == "format" and len(values) > 1 and kind != "spreadsheet":
            raise ValueError(f"{location} expected one format")
        yield location, kind, words, values


def _assignment(lines: list[str], line: int, kind: str):
    assignment = re.compile(rf"^\s*[\"']?{re.escape(kind)}[\"']?\s*=")
    for number in range(line, len(lines)):
        if assignment.match(lines[number]):
            return number + 1
    return line


def _names(location: str, words: object):
    if not isinstance(words, list) or not words:
        raise ValueError(f"{location} expected a list of names")
    for word in words:
        if not isinstance(word, str) or not word.strip():
            raise ValueError(f"{location} expected a name")
        yield word


def word_key(word: str):
    normalized = unicodedata.normalize("NFKC", word)
    return re.sub(r"[\s-]+", " ", normalized.casefold())


def register(
    seen: dict[str, tuple[tuple[str, ...], str]],
    token: str,
    word: str,
    values: tuple[str, ...],
    location: str,
):
    """Keep the first spelling and reject conflicting meanings."""
    if token not in seen:
        seen[token] = values, location
        return True
    previous, source = seen[token]
    if previous != values:
        raise ValueError(
            f"{location} duplicate name {word!r},"
            f" with another value in {source.partition(':')[0]}"
        )
    return False


def read_names(
    field: str,
    allowed: Collection[str],
    *kinds: str,
    reserved: Collection[str] = (),
    key: Callable[[str], str] = word_key,
    seen: dict[str, tuple[tuple[str, ...], str]] | None = None,
):
    """Group names by kind and map each to its values, empty for a notice."""
    result = {kind: {} for kind in kinds or ("names",)}
    if seen is None:
        seen = {}
    for word in reserved:
        seen[key(word)] = (word,), "the list of codes"

    pattern = field if "/" in field else f"*/{field}"
    entries = (
        entry
        for path in sorted(WORDS.glob(f"{pattern}.toml"))
        for entry in _entries(path, allowed)
    )
    for location, kind, words, values in entries:
        if kind not in result:
            raise ValueError(
                f"{location} unknown name kind, expected {tuple(result)}"
            )
        for word in _names(location, words):
            token = key(word)
            if not token.strip():
                raise ValueError(f"{location} expected a name")
            if register(seen, token, word, values, location):
                result[kind][unicodedata.normalize("NFKC", word)] = values

    return result


def format_key(word: str):
    return word_key(word).upper().replace(" 文件", "文件")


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
        key=format_key,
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
    )

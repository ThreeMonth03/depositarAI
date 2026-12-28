"""Check numbers, units and paired readings against the record."""

import re
from collections.abc import Mapping, Sequence
from itertools import combinations, pairwise

from depositarai.api.conversation.dates.calendar_eras import (
    _DIGITS,
    _ROC,
    _gregorian_year,
    number,
)
from depositarai.api.conversation.dates.calendar_eras import (
    _NUMBER as _YEAR_NUMBER,
)
from depositarai.api.conversation.dates.calendar_masking import (
    _MEASUREMENT_UNIT,
)
from depositarai.catalog.names import one_of, read_names, word_key
from depositarai.catalog.search_terms import _JOINING

from .evidence import Evidence, Source
from .record_text import _HAN, _LATIN, _YEAR, _normal

_NUMBER_WORDS = {
    word_key(word): value
    for word, (value,) in read_names(
        "number",
        {str(n) for n in range(1, 21)},
    )["names"].items()
    if value != "1"
}
_NUMBER_NAMES = one_of(_NUMBER_WORDS)
# "One" and 一 are also articles.
_NUMBER = re.compile(
    r"(?P<sign>(?:(?<![a-z\d])(?<!\d )[-−]|負) *)?"
    rf"(?:(?P<roc>{_ROC}\s*(?P<year>{_YEAR_NUMBER}))(?!\d)"
    r"|(?P<digits>(?:\d+|\.\d+)(?:[.,]\d+)*)"
    rf"|\b(?:{_NUMBER_NAMES})\b"
    r"|(?!一(?![〇零一二三四五六七八九十百千萬]))"
    r"[〇零一二三四五六七八九十廿卅百千萬兩]+)",
    re.IGNORECASE,
)
_GROUPED = re.compile(r"[1-9]\d{0,2}(?:,\d{3})+(?:\.\d+)?")
_UNIT = re.compile(rf"\s*({_MEASUREMENT_UNIT})", re.IGNORECASE)


def _decimal(digits: str):
    """Keep leading zeros in identifiers and all parts of dotted codes."""
    whole, dot, fraction = digits.partition(".")
    if not dot or "." in fraction:
        return digits
    fraction = fraction.rstrip("0")
    return (whole or "0") + (f".{fraction}" if fraction else "")


def _numeral(match: re.Match[str]):
    """Read Chinese numerals and explicit ROC years as in the calendar."""
    value = match[0].removeprefix(match["sign"] or "")
    if (key := word_key(value)) in _NUMBER_WORDS:
        return _NUMBER_WORDS[key]
    try:
        if match["roc"]:
            return str(_gregorian_year(number(match["year"]), "roc"))
        if all(char in _DIGITS for char in value):
            return "".join(str(_DIGITS[char]) for char in value)
        return str(number(value))
    except ValueError:
        return value


def _values(match: re.Match[str]):
    sign = "-" if match["sign"] else ""
    if not (digits := match["digits"]):
        return [sign + _numeral(match)]
    # Only a whole, correctly grouped integer part may lose its commas.
    if _GROUPED.fullmatch(digits):
        digits = digits.replace(",", "")
    first, *rest = digits.split(",")
    return [sign + _decimal(first), *map(_decimal, rest)]


def _numbers(fields: Sequence[Evidence]):
    """Keep each number's units and the field where it was read."""
    found: dict[str, dict[Source, set[str]]] = {}
    # A calendar era or a unit in one field cannot qualify another field.
    for item in fields:
        source = item.source
        for match in _NUMBER.finditer(_normal(item.text).casefold()):
            unit = _UNIT.match(match.string, match.end())
            *others, last = _values(match)
            for value in others:
                found.setdefault(value, {}).setdefault(source, set())
            units = found.setdefault(last, {}).setdefault(source, set())
            if unit:
                units.add(unit[1])
    return found


def _labels(text: str):
    return set(_LATIN.findall(text)) | set(_HAN.findall(text))


def _readings(text: str, years: dict[str, set[str]]):
    """Collect year readings and yield adjacent pairs with distinct labels."""
    text = text.casefold()
    matches = list(_NUMBER.finditer(text))
    for index, (first, second) in enumerate(pairwise(matches)):
        left, right = _values(first), _values(second)
        if len(left) != 1 or len(right) != 1 or _YEAR.fullmatch(right[0]):
            continue
        if _YEAR.fullmatch(left[0]):
            years.setdefault(left[0], set()).add(right[0])
            continue
        if left == right:
            continue
        start = matches[index - 1].end() if index else 0
        end = matches[index + 2].start() if index + 2 < len(matches) else None
        middle = text[first.end() : second.start()]
        before = _labels(text[start : first.start()])
        after = _labels(text[second.end() : end])
        a, b = _pair_labels(before, middle, after)
        if a - b and b - a:
            yield {left[0]: a - b, right[0]: b - a}


def _pair_labels(before: set[str], middle: str, after: set[str]):
    parts = _JOINING.split(middle)
    if len(parts) > 1:
        return before | _labels(parts[0]), after | _labels(parts[-1])
    if before:
        return before, _labels(middle)
    return _labels(middle), after


def _supports_pair(text: str, fields: Sequence[Evidence]):
    """A pair can change order, but its labels must travel with its values."""
    years: dict[str, set[str]] = {}
    claims = list(_readings(text, years))
    if not claims and len(years) < 2:
        return True

    record: dict[str, set[str]] = {}
    pairs: dict[frozenset[str], list[dict[str, set[str]]]] = {}
    for field in fields:
        for pair in _readings(field.text, record):
            pairs.setdefault(frozenset(pair), []).append(pair)
    for a, b in combinations(years.keys() & record.keys(), 2):
        if (
            len(years[a]) == len(years[b]) == 1
            and years[a] != years[b]
            and years[a] == record[b]
            and years[b] == record[a]
        ):
            return False
    return all(_agrees(c, pairs.get(frozenset(c), ())) for c in claims)


def _agrees(claim: dict[str, set[str]], pairs: Sequence[dict[str, set[str]]]):
    a, b = claim
    reversed_pair = False
    for pair in pairs:
        if claim[a] & pair[a] and claim[b] & pair[b]:
            return True
        if claim[a] & pair[b] and claim[b] & pair[a]:
            reversed_pair = True
    return not reversed_pair


def _supports_numbers(
    text: str,
    record: Mapping[str, dict[Source, set[str]]],
    hits: set[Source],
):
    for value, claim in _numbers([Evidence(None, text)]).items():
        sources = record.get(value)
        required = claim[Source(None)]
        if not sources or not required <= set().union(*sources.values()):
            return False
        hits.update(
            source
            for source, units in sources.items()
            if not required or units & required
        )
    return True

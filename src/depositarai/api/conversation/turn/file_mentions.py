"""Read file formats and suffixes with the wording of their lists."""

import re
from collections.abc import Iterable, Mapping, Sequence
from itertools import batched, pairwise

from depositarai.api.conversation.dates.calendar_masking import (
    DATE_CLAUSE,
    same_clause,
)
from depositarai.api.conversation.format_wording import (
    _ARCHIVE_FORMAT,
    _PROGRAMS,
    FORMAT_LABEL,
    omitted_file_formats,
    required_together,
    split_clauses,
)
from depositarai.catalog.names import WORDS, one_of

from .file_polarity import (
    continues_list,
    file_polarity,
    nearby_refusal,
    optional_members,
    overriding_cue,
    refuses_run,
    separates_values,
    suffix_operation,
)
from .file_words import (
    FORMAT_WORDS,
    format_word_values,
)
from .mention_parts import Cue, Found, _direction, _signed
from .operands import Operand
from .wording import without_edits

_THIRD_LANGUAGE = any(
    path.parent.name not in {"en", "zh-TW"}
    and path.suffix in {".toml", ".txt", ".tsv"}
    and path.is_file()
    for path in WORDS.glob("*/*")
)


_EXCEL = one_of(
    word
    for word, values in FORMAT_WORDS["office"].items()
    if values == ("XLSX",)
)
_SHEETS = one_of(
    word for word in FORMAT_WORDS["spreadsheet"] if not word.isascii()
)
_PROGRAM = one_of(_PROGRAMS).replace(r"\ ", r"\s+")
_TOOL = re.compile(
    rf"(?<![a-z0-9.])(?:(?P<excel>{_EXCEL})"
    rf"(?:\s*的?\s*(?:{_SHEETS}))?|{_PROGRAM})(?![a-z0-9])",
    re.I,
)


def tool_operands(query: str):
    """Read programs and file types that the shared reader leaves out."""
    for match in _TOOL.finditer(query):
        values = format_word_values(match["excel"]) if match["excel"] else ()
        yield Operand("formats", match.span(), match[0], values)
    for name in omitted_file_formats(query):
        named = re.search(re.escape(name), query, re.I)
        if match := named or _ARCHIVE_FORMAT.search(query):
            yield Operand("formats", match.span(), match[0], ())


def _apart(
    text: str, chosen: Sequence[Found], files: Iterable[Operand | Found]
):
    """In 不要 CC BY，但要 PDF, a refusal of CC BY is no refusal of PDF.

    In "no CC BY, PDF" only the planner can tell what the comma separates.
    """
    for item in chosen:
        gaps = [
            text[min(item.span[1], last) : max(item.span[0], first)]
            for first, last in (file.span for file in files)
        ]
        if all(
            DATE_CLAUSE.search(gap) and not separates_values(gap.strip())
            for gap in gaps
        ):
            yield item._replace(cue="exclude")


def _files(text: str, operands: Sequence[Operand], others: Sequence[Found]):
    # A label belongs to its value, even for the readers of "both" and "not".
    original = text
    for item in operands:
        start = item.span[0]
        if item.field == "formats" and (
            label := FORMAT_LABEL.search(text[:start])
        ):
            text = text[: label.start()] + " " * len(label[0]) + text[start:]
    together = {
        "formats": required_together(text),
        "extensions": frozenset(_suffixes_together(text)),
    }
    groups: dict[Cue, dict] = {
        "together": together,
        "optional": {key: optional_members(text, key) for key in together},
    }
    lists = _lists(text, sorted(operands, key=lambda item: item.span))
    spans = [(items[0].span[0], items[-1].span[1]) for items in lists]
    own = _without_refused(text, others, spans)
    edges = [0, *(edge for span in spans for edge in span), len(text)]
    gaps = [own[slice(*at)] for at in batched(edges, 2, strict=True)]
    # The words of a value, and whether no other value follows them.
    around = [
        (*sides, index == len(spans))
        for index, sides in enumerate(pairwise(gaps), 1)
    ]
    polarities: list[Cue | None] = [
        overriding_cue(before, after, is_last=is_last)
        or file_polarity(own[:start], own[end:])
        for (before, after, is_last), (start, end) in zip(
            around, spans, strict=True
        )
    ]
    refusals = _refusals(gaps, around, polarities)
    end = 0
    for index, (items, polarity, refused) in enumerate(
        zip(lists, polarities, refusals, strict=True), 1
    ):
        sides = _past_commas(gaps, index)
        for item in items:
            cue = polarity or _group_cue(item, groups) or refused
            if item.values and cue in {None, "", "keep"}:
                # In "add CSV without dropping PDF", only PDF is to stay.
                cue = _direction(text, item, end, ends=cue != "keep") or cue
            cue = _unread_format(cue, item, items, sides, original)
            end = item.span[1]
            yield Found(item.span, item.field, item.values, cue)


def _past_commas(gaps: Sequence[str], index: int):
    """In "ohne PDF, CSV" the unread word stands beside both formats."""
    if not _THIRD_LANGUAGE:
        return None
    words = [gap if gap.strip(" ,") else "" for gap in gaps]
    before = next(filter(None, reversed(words[:index])), "")
    return before, next(filter(None, words[index:]), "")


def _unread_format(
    cue: Cue,
    item: Operand,
    items: Sequence[Operand],
    sides: tuple[str, str] | None,
    text: str,
) -> Cue:
    """In PDFまたはCSV、XLSX以外 the planner must decide about CSV."""
    if sides is None or item.field != "formats" or not item.values:
        return cue
    if _signed(text, Found(item.span, item.field, item.values), None).signed:
        return cue
    before, after = sides
    if cue and not (
        cue == "exclude"
        and item != items[-1]
        and file_polarity("", after) == "exclude"
        and not file_polarity(before, "")
    ):
        return cue
    words = map(without_edits, same_clause(before, after))
    return "unclear_refusal" if any(map(str.isalpha, "".join(words))) else cue


def _without_refused(
    text: str, others: Sequence[Found], spans: Sequence[tuple[int, int]]
):
    """Blank each refused period or place with the refusal that it owns.

    In "CSV, not from 2019" nothing rejects CSV. A list shares its refusal.
    """
    for item in others:
        start, end = item.span
        first = max((b for _, b in spans if b <= start), default=0)
        last = min((a for a, _ in spans if a >= end), default=len(text))
        gaps = text[first:start], text[end:last]
        if item.cue != "exclude" or any(
            continues_list(gap.strip(" 的")) for gap in gaps
        ):
            continue
        start -= len(DATE_CLAUSE.split(gaps[0])[-1])
        end += len(DATE_CLAUSE.split(gaps[1], maxsplit=1)[0])
        text = text[:start] + " " * (end - start) + text[end:]
    return text


def _refusals(
    gaps: Sequence[str],
    around: Sequence[tuple[str, str, bool]],
    polarities: Sequence[Cue | None],
) -> list[Cue]:
    """Say for each list whether a word near it rejects it or could do so.

    In "no CSV, PDF" only the planner can tell what the comma separates.
    """
    found: list[Cue] = [
        nearby_refusal(before, after, is_last=is_last)
        for before, after, is_last in around
    ]
    first = 0
    for last, gap in enumerate(gaps[1:]):
        if last + 1 < len(polarities) and separates_values(gap):
            continue
        ends = [polarities[index] or found[index] for index in (first, last)]
        shared = refuses_run(gaps[first], gap, *ends)
        for index in range(first, last + 1):
            if found[index] not in {"exclude", "undecided"}:
                found[index] = shared or found[index]
        first = last + 1
    return found


def _group_cue(
    item: Operand,
    groups: Mapping[Cue, Mapping[str, set[str] | frozenset[str]]],
) -> Cue:
    """Say whether the message requires the value with others or waives it."""
    for cue, values in groups.items():
        if item.values and values[item.field].issuperset(item.values):
            return cue
    return ""


def _lists(text: str, operands: Sequence[Operand]):
    """Group the values of one list, which share the words around them."""
    lists: list[list[Operand]] = []
    for item in operands:
        if lists and continues_list(
            text[lists[-1][-1].span[1] : item.span[0]]
        ):
            lists[-1].append(item)
        else:
            lists.append([item])
    return lists


def _suffixes_together(text: str):
    for clause in split_clauses(text):
        yield from (value.lstrip(".") for value in suffix_operation(clause))

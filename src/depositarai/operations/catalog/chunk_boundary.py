"""Zero-overlap boundary search from Fess 15.8.0.

We translated the parts of LengthChunker and ChunkBoundaryFinder that we need
from Java to Python.
https://github.com/codelibs/fess/tree/219f3b5071697bd98e8efa3d174d21c78d883dff
Copyright 2012-2025 CodeLibs Project and the Others. Apache License 2.0,
https://www.apache.org/licenses/LICENSE-2.0

chunk_unicode.txt lists characters of the Unicode Character Database, as Java
21 has them. words/en/territories.txt has the notice of its Unicode License V3.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path

SPACE = "\u0085\u00a0\u2007\u202f\u200b"
NEWLINE = "\n\r\u0085\u2028\u2029"
CLOSING = """)]}\u0022'）］｝」｣』】〕》〉’”"""
OPENING = "([{（［｛「｢『【〔《〈‘“"
TERMINATOR = ".!?。．｡！？‥…‼⁇⁈⁉۔؟։׃;।॥།༎။។៕።᠃᠅᙮჻๛⸼"
CLAUSE = ",;:-、，；：､･・‐–—―〜～،؛՝፣᠂᠄၊៖་๚"
REQUIRES_SPACE = ".,;:"
BLOCKED_BY_DIGIT = "-‐．，：〜～"
GLUE = "\u2060\ufeff\u200c"
ZWJ = "\u200d"
MARKS = (
    (0xFE00, 0xFE0F),
    (0xE0100, 0xE01EF),
    (0x1F3FB, 0x1F3FF),
    (0xE0020, 0xE007F),
    (0x1160, 0x11FF),
    (0xD7B0, 0xD7FF),
)
JOINERS = (
    (0x2066, 0x2068),
    (0x202A, 0x202B),
    (0x202D, 0x202E),
    (0x0E40, 0x0E44),
    (0x0EC0, 0x0EC4),
)


@lru_cache(maxsize=1)
def _properties():
    ranges = {"script": [], "@d": [], "@s": [], "@m": []}
    path = Path(__file__).with_name("chunk_unicode.txt")
    for line in path.read_text(encoding="ascii").splitlines():
        if line.startswith("#"):
            continue
        key, *values = line.split()
        for text in values:
            first, _, last = text.partition("-")
            ranges[key if key.startswith("@") else "script"].append(
                (int(first, 16), int(last or first, 16), key)
            )
    for intervals in ranges.values():
        intervals.sort()
    return {
        kind: (tuple(item[0] for item in items), tuple(items))
        for kind, items in ranges.items()
    }


def _property(kind: str, character: str):
    if not character:
        return None
    point = ord(character)
    starts, entries = _properties()[kind]
    position = bisect_right(starts, point) - 1
    if position >= 0 and point <= entries[position][1]:
        return entries[position][2]
    return None


def _space(character: str):
    return character in SPACE or bool(_property("@s", character))


def _skip(character: str):
    return character in CLOSING or _space(character)


def _safe(text: str, cut: int):
    if cut == len(text):
        return True
    after, before = text[cut], text[cut - 1]
    return not (_continuation(after) or _joiner(before))


def _continuation(character: str):
    return (
        character in GLUE + ZWJ + "\uff9e\uff9f\u0e33\u0eb3"
        or bool(_property("@m", character))
        or any(low <= ord(character) <= high for low, high in MARKS)
    )


def _joiner(character: str):
    return character in GLUE + ZWJ + "\r\u17d2" or any(
        low <= ord(character) <= high for low, high in JOINERS
    )


def _script_boundary(before: str, after: str):
    left = _property("script", before)
    right = _property("script", after)
    return left and right and left != right


def _strong(
    character: str, newline: bool, space: bool, blocked: bool | str | None
):
    return not blocked and (
        newline
        or character in TERMINATOR
        and (character not in REQUIRES_SPACE or space)
    )


def _weak(
    character: str, closing: bool, space: bool, blocked: bool | str | None
):
    return (
        space
        or closing
        or character in CLAUSE
        and character not in REQUIRES_SPACE
        and not blocked
    )


def _backward(text: str, offsets: Sequence[int], start: int, ideal: int):
    floor = max(start + 1, bisect_left(offsets, offsets[ideal] - 160))
    weak = script = None
    cut = ideal
    while cut >= floor:
        candidate = cut
        newline = space = closing = False
        while cut >= floor and _skip(text[cut - 1]):
            character = text[cut - 1]
            newline |= character in NEWLINE
            space |= _space(character)
            closing |= character in CLOSING and character not in "\u0022'"
            cut -= 1
        if cut < floor:
            if _safe(text, candidate):
                if newline:
                    return candidate, None
                if weak is None and (space or closing):
                    weak = candidate
            break
        before, after = text[cut - 1], text[cut]
        blocked = before in BLOCKED_BY_DIGIT and _property("@d", after)
        if _safe(text, candidate):
            if _strong(before, newline, space, blocked):
                return candidate, None
            if weak is None and _weak(before, closing, space, blocked):
                weak = candidate
        weak, script = _fallback(text, cut, weak, script, before, after)
        cut -= 1
    return None, weak if weak is not None else script


def _fallback(
    text: str,
    cut: int,
    weak: int | None,
    script: int | None,
    before: str,
    after: str,
):
    if weak is None and _safe(text, cut):
        if after in OPENING:
            weak = cut
        elif script is None and _script_boundary(before, after):
            script = cut
    return weak, script


def _forward(text: str, offsets: Sequence[int], ideal: int):
    ceiling = min(offsets[-1], offsets[ideal] + 40)
    end = bisect_left(offsets, ceiling)
    for index in range(ideal, end):
        character = text[index]
        newline = character in NEWLINE
        if not newline and character not in TERMINATOR:
            continue
        cut = index + 1
        space = False
        while cut < end and _skip(text[cut]):
            space |= _space(text[cut])
            cut += 1
        after = text[index + 1 : index + 2]
        blocked = character in BLOCKED_BY_DIGIT and _property("@d", after)
        if (
            offsets[cut] <= ceiling
            and _safe(text, cut)
            and _strong(character, newline, space or cut == len(text), blocked)
        ):
            return cut
    return None


def _hard_cut(text: str, start: int, ideal: int):
    for cut in range(ideal, max(start, ideal - 16), -1):
        if _safe(text, cut):
            return cut
    for cut in range(ideal + 1, min(len(text), ideal + 16) + 1):
        if _safe(text, cut):
            return cut
    return ideal


def split(text: str, *, max_chunks: int):
    """Split valid Unicode using the deployed 800/160/40 UTF-16 windows."""
    if not text or all(_property("@s", character) for character in text):
        return []
    offsets = [0]
    for character in text:
        offsets.append(offsets[-1] + (2 if ord(character) > 0xFFFF else 1))
    result = []
    start = 0
    while start < len(text) and len(result) < max_chunks:
        ideal = bisect_right(offsets, offsets[start] + 800) - 1
        if ideal == len(text):
            end = ideal
        else:
            strong, weak = _backward(text, offsets, start, ideal)
            end = strong or _forward(text, offsets, ideal) or weak
            if end is None:
                end = _hard_cut(text, start, ideal)
        result.append(text[start:end])
        start = end
    return result

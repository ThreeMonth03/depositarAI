"""Find a missing entry of a description in another text of its record.

At night a program asks a language model for a passage that states the entry.
A model can invent one. So a quote counts only if it stands word for word in
one text of the record. The page shows the characters of the record there, and
never those of the model.
"""

import hashlib
import json
import os
import re
import unicodedata
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any, NamedTuple

from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.public_values import between_contacts, citation_text
from depositarai.catalog.resources import MAX_EXCERPT_CHARS
from depositarai.private_files import identity
from depositarai.serialization import canonical_json, strict_json

from .fact_question import ITEMS, MAX_QUOTE_CHARS, MODEL_SHA, check, search
from .query import RecordText

# A program writes this file at night in the cache folder of the refresh. It
# has a few hundred bytes for a dataset.
FOLDER = "found-facts"
ANSWERS_FILE = "answers.json"
MAX_ANSWERS_BYTES = 4_000_000
# The longest record on which we have measured the answers.
MAX_RECORD_CHARS = 6600
# The measured question asks for every missing item. But of the passages about
# how the data were made, too many were wrong (#1475), so nobody sees them.
SHOWN = "time", "place"
_HAN = r"[\u3400-\u9fff]"
_LETTER = rf"(?!{_HAN})[^\W\d_]"
_SIGN = rf"(?:\d|{_LETTER})"
_NUMERAL = "[\\d〇零一二三四五六七八九十百千萬]"
# A place within a word or a number. Half of "cannot", "non-commercial",
# "2023.5" or "-5" can say something else.
_WITHIN = (
    rf"(?:(?<={_SIGN})(?={_SIGN})|(?<={_NUMERAL})(?={_NUMERAL})"
    rf"|(?<={_LETTER})(?=['’‐-]{_LETTER})|(?<={_LETTER}['’‐-])(?={_LETTER})"
    r"|(?<=\d)(?=[.,:/⁄~–-]\d)|(?<=\d[.,:/⁄~–-])(?=\d)"
    r"|(?<!\w[-−])(?<=[-−])(?=\d))"
)
_END = re.compile(r"[。;!?；！？\n\r]|\.\s")
# A date alone doesn't say what happened then, and the schedule of building
# works says nothing about the data.
_DATE = re.compile(
    r"(?:施工(?:期間為)?)?[\d\s年月日度至到民國中華西元上下期間()/.~,:。–—-]*"
)
# The stage of a project, such as "施工階段", doesn't say when it was.
_STAGE = re.compile(
    r"階段|阶段|施工[前中後后]|(?<![a-z])(?:stage|phase)s?(?![a-z])", re.I
)
# 108 年, 2019, 201904, 20190403, 1080403, 108/4/3
_YEAR = re.compile(
    rf"{_NUMERAL}\s*年"
    r"|(?<!\d)(?:1[5-9]|20)\d\d(?:[01]\d(?:[0-3]\d)?)?(?!\d)"
    r"|(?<!\d)1\d\d[01]\d[0-3]\d(?!\d)|\d{2}([/.-])\d\d?\1\d"
)


class Found(NamedTuple):
    quote: str
    place: RecordText
    # The name of the file, for its description and its text.
    file: str = ""


Answers = Mapping[str, Mapping[str, str]]
_kept: dict[tuple[int, ...], Answers] = {}


class Question(NamedTuple):
    """A record with the entries that it lacks."""

    items: tuple[str, ...]
    record: Mapping[str, Any]

    def digest(self):
        """Name everything that decides about the answer.

        After a change of the record, the question or the model, nobody finds
        the old answer any more.
        """
        requests = search(self.items), check(self.items)
        parts = [MODEL_SHA, requests, self.record]
        return hashlib.sha256(canonical_json(parts)).hexdigest()

    def answer(self, ask: Callable[..., Mapping[str, Any]]):
        """Return a passage for each item that the model finds.

        The model reads the record first, and then only its passages, because
        a visitor sees them alone, too.

        :param ask: send a prompt, a schema and the texts to the model.
        """
        texts = {name: text for name, text in self.record.items() if text}
        # The measured question gives column names as the text of their file.
        texts["files"] = [
            {
                name.replace("columns", "read_text"): text
                for name, text in file.items()
                if text
            }
            for file in self.record["files"]
        ]
        reply = ask(*search(self.items), texts)
        passages = self._passages(reply)
        if not passages:
            return {}
        texts = {"title": self.record["title"], "passages": passages}
        checked = ask(*check(passages), texts)
        good = {"about": "data", "states": "yes"}
        return {
            item: passage
            for item, passage in passages.items()
            if checked.get(item) == good and item in SHOWN
        }

    def _passages(self, reply: Mapping[str, Mapping[str, str]]):
        quotes = {
            item: row["quote"]
            for item, row in reply.items()
            if row["states"] == "yes"
        }
        passages = {
            item: _whole(fact, self.record)
            for item, fact in self._found(quotes).items()
        }
        return {
            item: fact.quote for item, fact in self.accepted(passages).items()
        }

    def accepted(self, passages: Mapping[str, str]) -> dict[str, Found]:
        """Keep the passages that stand in the record and say something.

        The page also checks the saved ones, so that a new rule reaches them.
        """
        found = self._found(passages)
        if "time" in found and not _says_when(found["time"].quote):
            del found["time"]
        return found

    def _found(self, quotes: Mapping[str, str]) -> dict[str, Found]:
        found = {
            item: find(quote, self.record)
            for item, quote in quotes.items()
            if item in self.items
        }
        return {item: fact for item, fact in found.items() if fact}


def _says_when(quote: str):
    """Tell whether a passage is more than a bare date or a bare stage."""
    if _DATE.fullmatch(quote):
        return False
    return not _STAGE.search(quote) or bool(_YEAR.search(quote))


def read_answers(folder: Path) -> Answers:
    """Return the saved answers. A damaged row or file has none.

    They stay in memory until the file changes. All requests share them, so
    nobody may change them.
    """
    try:
        with (folder / ANSWERS_FILE).open("rb") as file:
            # A change after this line gives the file another identity.
            state = identity(os.fstat(file.fileno()))
            answers = _kept.get(state)
            if answers is None:
                answers = _rows(file.read(MAX_ANSWERS_BYTES + 1))
                _kept.clear()
                _kept[state] = answers
    except OSError:
        return {}
    return answers


def _rows(raw: bytes) -> Answers:
    if len(raw) > MAX_ANSWERS_BYTES:
        return {}
    try:
        rows = strict_json(raw).items()
    except (ValueError, AttributeError, RecursionError):
        return {}
    return {
        digest: row
        for digest, row in rows
        if isinstance(row, dict)
        and all(isinstance(quote, str) for quote in row.values())
    }


def question(bundle: CatalogBundle, dataset: str, result: Mapping[str, Any]):
    """Return what to ask about a dataset of the loaded catalog, or None.

    :param result: what the function ``completeness`` says about the dataset.
    """
    document, display = bundle.by_id[dataset], bundle.display[dataset]
    items = tuple(i for i in ITEMS if i in result["missing"])
    if not result["tables"]:
        items += ("contents",)
    contexts = {
        row["resource_id"]: row for row in document["resource_context"]
    }
    unread = {"excerpt": "", "columns": ()}
    record = {
        "title": document["title"],
        "notes": document["notes"],
        "remarks": display["remarks"],
        "process_step": display["process_step"],
        "keywords": list(bundle.condition_metadata[dataset]["keywords"]),
        "files": [
            {
                "name": file["name"],
                "description": file["description"],
                "format": file["format"],
                "read_text": read["excerpt"],
                "columns": " ".join(read["columns"]),
            }
            for file in display["resources"]
            for read in [contexts.get(file["id"], unread)]
        ],
    }
    size = len(json.dumps(record, ensure_ascii=False))
    if not set(SHOWN) & set(items) or size > MAX_RECORD_CHARS:
        return None
    return Question(items, record)


def find(quote: str, record: Mapping[str, Any]):
    """Return the passage of the record that a quote repeats, or None.

    The quote may have other spaces, full-width characters or capitals. This
    only helps to find the passage, because the result has the characters of
    the record. HTML gets no exception, because the catalog has none.
    """
    if len(quote) > MAX_QUOTE_CHARS or sum(map(str.isalnum, quote)) < 2:
        return None
    pattern = _pattern(quote)
    for place, file, text in _texts(record):
        # A part of a telephone number would no longer look like one.
        for piece in between_contacts(text):
            if match := pattern.search(piece):
                return Found(match[0], place, citation_text(file))
    return None


def _whole(fact: Found, record: Mapping[str, Any]):
    """Return the short text or the sentence around a passage."""
    quote, pattern = fact.quote, _pattern(fact.quote)
    # "Taiwan" must not find the sentence about "Taiwanese".
    texts = (
        (place, text, pattern.search(text))
        for place, _, text in _texts(record)
    )
    place, text, match = next((row for row in texts if row[2]), ("", "", None))
    # A contact detail can touch it. The text of a file often has no sentences.
    if not match or place == "file_text":
        return quote
    if len(text) > 150:
        left = [end.end() for end in _END.finditer(text, 0, match.start())]
        right = _END.search(text, match.end() - 1)
        text = text[max(left, default=0) : right and right.start() + 1]
    # It can be too long, or have a telephone number beside the quote.
    wider = find(text.strip(), record)
    return wider.quote if wider else quote


def _pattern(quote: str):
    """Match a quote as whole words and numbers.

    Spaces must be where the quote has them, except beside a Chinese
    character.
    """
    words = unicodedata.normalize("NFKC", quote).split()
    text = re.sub(rf"(?<={_HAN}) | (?={_HAN})", "", " ".join(words))
    text = re.escape(text).replace(r"\ ", r"\s+")
    text = re.sub(rf"(?<={_HAN})(?=.)|(?<=.)(?={_HAN})", r"\\s*", text)
    return re.compile(rf"(?!{_WITHIN}){text}(?!{_WITHIN})", re.IGNORECASE)


def _texts(record: Mapping[str, Any]) -> Iterator[tuple[RecordText, str, str]]:
    yield "title", "", record["title"]
    yield "notes", "", record["notes"]
    yield "remarks", "", record["remarks"]
    yield "process", "", record["process_step"]
    for word in record["keywords"]:
        yield "keywords", "", word
    for file in record["files"]:
        yield "file_name", "", file["name"]
        yield "file_description", file["name"], file["description"]
        text = file["read_text"]
        cut = "...[truncated]" if len(text) >= MAX_EXCERPT_CHARS else ""
        yield "file_text", file["name"], text + cut

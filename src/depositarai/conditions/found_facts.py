"""Find a missing entry of a description in another text of its record.

At night a program asks a language model for a passage that states the entry.
A model can invent one. So a quote counts only if it stands word for word in
one text of the record. The page shows the characters of the record there, and
never those of the model.
"""

import hashlib
import json
import re
import unicodedata
from collections.abc import Collection, Iterator, Mapping
from typing import Any, NamedTuple

from depositarai.catalog.public_values import between_contacts, citation_text
from depositarai.catalog.resources import MAX_EXCERPT_CHARS
from depositarai.serialization import canonical_json

from . import fact_question
from .fact_question import MAX_QUOTE_CHARS
from .query import RecordText

# The longest record on which we have measured the answers.
MAX_RECORD_CHARS = 6600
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


class Found(NamedTuple):
    quote: str
    place: RecordText
    # The name of the file, for its description and its text.
    file: str = ""


class Question(NamedTuple):
    """A record with the entries that it lacks."""

    items: tuple[str, ...]
    record: Mapping[str, Any]

    def digest(self, model: str):
        """Name everything that decides about the answer.

        After a change of the record, the question or the model, nobody finds
        the old answer any more.
        """
        parts = [
            model,
            fact_question.OPTIONS,
            fact_question.prompt(self.items),
            fact_question.schema(self.items),
            self.record,
        ]
        return hashlib.sha256(canonical_json(parts)).hexdigest()

    def accepted(self, quotes: Mapping[str, str]) -> dict[str, Found]:
        """Keep the quotes that stand in the record."""
        found = {
            item: find(quote, self.record)
            for item, quote in quotes.items()
            if item in self.items
        }
        return {item: fact for item, fact in found.items() if fact}


def question(
    document: Mapping[str, Any],
    metadata: Mapping[str, Any],
    display: Mapping[str, Any],
    missing: Collection[str],
):
    """Return what to ask about a dataset of a loaded catalog, or None."""
    items = tuple(item for item in fact_question.ITEMS if item in missing)
    texts = {
        context["resource_id"]: context["excerpt"]
        for context in document["resource_context"]
    }
    record = {
        "title": document["title"],
        "notes": document["notes"],
        "remarks": display["remarks"],
        "process_step": display["process_step"],
        "keywords": list(metadata["keywords"]),
        "files": [
            {
                "name": file["name"],
                "description": file["description"],
                "format": file["format"],
                "read_text": texts.get(file["id"], ""),
            }
            for file in display["resources"]
        ],
    }
    size = len(json.dumps(record, ensure_ascii=False))
    if not items or size > MAX_RECORD_CHARS:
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

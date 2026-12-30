"""Choose the query forms for recall and for each passage."""

import re
import unicodedata
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from depositarai.catalog.query import HAN, normalize_query

if TYPE_CHECKING:
    from .schemas import RetrievalText

# Han ideographs; Latin words, kana and Hangul mark other languages.
_OTHER = re.compile("[A-Za-z]+|[\u3040-\u30ff\uac00-\ud7af]")


def is_chinese(text: str):
    """One Han character and an uppercase acronym also count as Chinese."""
    han = len(HAN.findall(text))
    other = _OTHER.findall(text)
    if han == len(other) == 1:
        return len(other[0]) > 1 and other[0].isupper()
    return han > len(other)


def ranking_queries(
    request: "RetrievalText",
    rows: Sequence[Mapping[str, Any]],
    message_words: str = "",
):
    """Return the query text that ranks each row.

    The reranker scores a query and metadata in different languages far
    lower for the same need, often below the relevance floor. Rows whose
    title, tags and description are not in the query's language, Chinese
    or not, are therefore ranked with the query's translation when one was
    supplied: the Chinese form of a query not written in Chinese, or the
    first English form of a Chinese query. Other forms never rank.

    The words of the message follow the query itself. They don't decide its
    language, because a message can mix two.
    """
    query = unicodedata.normalize("NFKC", request.query)
    chinese = is_chinese(query)
    other = next(iter(translated_forms(request)), None)
    words = unicodedata.normalize("NFKC", message_words)
    query = f"{query} {words}".strip()
    if other is None:
        return [query] * len(rows)
    other = unicodedata.normalize("NFKC", other)
    return [
        other
        if is_chinese(" ".join([row["title"], *row["tags"], row["notes"]]))
        != chinese
        else query
        for row in rows
    ]


def translated_forms(request: "RetrievalText"):
    """Keep the spelling of the other-language forms before recall."""
    if is_chinese(unicodedata.normalize("NFKC", request.query)):
        return request.query_en
    return [request.query_zh] if request.query_zh is not None else []


def alternate_queries(request: "RetrievalText"):
    """Return the other forms of a query that also retrieve candidates.

    Metadata in one language shares few words with a query in another, and
    its vectors are often not the nearest either, so neither index branch
    finds it. A query not written in Chinese therefore also retrieves with
    its Chinese form, and a Chinese query with its English forms, when they
    were supplied. These forms only add candidates; ranking_queries
    decides which text ranks each.
    """
    query = normalize_query(request.query).casefold()
    texts: dict[str, str | None] = {query: None}
    for form in map(normalize_query, translated_forms(request)):
        texts.setdefault(form.casefold(), form)
    return [text for text in texts.values() if text is not None]

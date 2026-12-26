"""Compare catalog text, topics and the original headers of CSV files."""

import re
import unicodedata
from collections.abc import Mapping, Sequence
from typing import Any

from .query import HAN

_WORD = re.compile(r"[a-z0-9]+|[\u3400-\u9fff]+")
_HAN = re.compile(r"[\u3400-\u9fff]+")
_DECIMAL = re.compile(r"\.\d")
_CAMEL = re.compile(r"(?<=[a-z])(?=[A-Z])")


def literal_text(text: str):
    """Compare the same written words across case, width and 台/臺."""
    return unicodedata.normalize("NFKC", text).casefold().replace("臺", "台")


def _topic_pattern(text: str):
    """Keep Han substrings but match whole Latin words at either edge."""
    topic = literal_text(text)
    pattern = re.escape(topic)
    # A Han character can sit directly beside a Latin word.
    word = rf"[^\W{HAN.pattern[1:-1]}]"
    if re.match(word, topic):
        pattern = f"(?<!{word})" + pattern
    if re.search(f"{word}$", topic):
        pattern += f"(?!{word})"
    return re.compile(pattern)


def topic_patterns(forms: Sequence[str]):
    return tuple(_topic_pattern(form) for form in forms)


def mentions_topic(
    doc: Mapping[str, Any], patterns: tuple[re.Pattern[str], ...]
):
    """Count a dataset once across both fields and all supplied forms."""
    for key in ("title", "notes"):
        text = literal_text(doc[key])
        if any(pattern.search(text) for pattern in patterns):
            return True
    return False


def catalog_comparison_key(value: str) -> str:
    """Normalize catalog text for comparison across display and evidence."""
    return "".join(
        char
        for char in unicodedata.normalize("NFKC", value).casefold()
        if char.isalnum()
    )


# Words that any catalog card may hold. They are no subject evidence.
_GENERIC_TERMS = re.compile(
    r"[資资]料集?|[數数][據据]|清[單单]|名[單单]|[統统][計计]|[紀記记][錄录]|"
    r"[的之和與与及]|\b(?:a|an|and|or|the|of|for|in|on|to|by|with|from|"
    r"data(?:sets?)?|lists?|records?|statistics|information|files?)\b",
    re.I,
)


def search_terms(text: str):
    """Return the words of a text, and each pair of Chinese characters."""
    words = _WORD.findall(unicodedata.normalize("NFKC", text).casefold())
    return set(words).union(
        pair
        for word in words
        if _HAN.fullmatch(word)
        for pair in (word[i : i + 2] for i in range(len(word) - 1))
    )


def subject_terms(text: str):
    return {
        term
        for term in search_terms(_GENERIC_TERMS.sub(" ", text))
        if not _HAN.fullmatch(term) or len(term) == 2
    }


def _header_words(text: str):
    """Split at punctuation and between Han and other scripts."""
    start = 0
    for index, char in enumerate(text):
        if unicodedata.category(char).startswith("M"):
            if start == index:
                start += 1
            continue
        if _continues_word(text, start, index):
            continue
        if start < index:
            yield text[start:index]
        start = index if char.isalnum() else index + 1
    if start < len(text):
        yield text[start:]


def _continues_word(text: str, start: int, index: int):
    han = bool(_HAN.match(text, start))
    if text[index].isalnum():
        return han == bool(_HAN.match(text, index))
    return start < index and not han and bool(_DECIMAL.match(text, index))


def column_terms(text: str):
    """Keep codes such as pH and PM2.5, and add words from camel case."""
    terms: set[str] = set()
    for word in _header_words(unicodedata.normalize("NFKC", text)):
        terms.add(word.casefold())
        if _HAN.fullmatch(word):
            terms.update(search_terms(word))
        elif len(word) > 2:
            terms.update(part.casefold() for part in _CAMEL.split(word))
    return terms

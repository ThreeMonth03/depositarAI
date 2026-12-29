"""Compare catalog text, topics and the original headers of CSV files."""

import re
import unicodedata
from collections.abc import Mapping, Sequence
from typing import Any, NamedTuple

from .language import ENGLISH_WORDS
from .query import HAN

_WORD = re.compile(r"[a-z0-9]+|[\u3400-\u9fff]+")
_HAN = re.compile(r"[\u3400-\u9fff]+")
_DECIMAL = re.compile(r"\.\d")
# An apostrophe inside a word is no quotation mark.
_QUOTES = re.compile(
    r"[\"“”「」『』]|(?<![a-zA-Z0-9])['‘’]|['‘’](?![a-zA-Z0-9])"
)
_JOINING = re.compile(r"以?及|和|與|跟|and|[、，,;；&+]", re.I)
_CAMEL = re.compile(r"(?<=[a-z])(?=[A-Z])")


def literal_text(text: str):
    """Compare the same words across case, width, spacing and 台/臺."""
    folded = unicodedata.normalize("NFKC", text).casefold()
    return " ".join(folded.replace("臺", "台").split())


_DATA_NOUN = r"資料集?|\s+data(?:sets?)?\b"


def names_data(text: str):
    """Whether the words name data itself, as in a count of datasets."""
    return bool(re.search(_DATA_NOUN, " " + text, re.I))


def _edges(topic: str, quoted: Sequence[str]):
    """Whether a quotation holds the first and the last words."""
    text = literal_text(_QUOTES.sub("", topic))
    phrases = tuple(literal_text(_QUOTES.sub("", item)) for item in quoted)
    return text.startswith(phrases), text.endswith(phrases)


def count_subject(topic: str, quoted: Sequence[str] = ()):
    """Drop a trailing dataset noun unless it stands alone or is quoted."""
    if _edges(topic, quoted)[1]:
        return topic
    subject = re.sub(rf"(?:{_DATA_NOUN})$", "", topic, flags=re.I)
    return subject.rstrip() or topic


def phrase_core(topic: str, quoted: Sequence[str] = ()):
    """Allow a copied grammatical frame at the edge of a whole phrase."""
    first, last = _edges(topic, quoted)
    core = topic
    if not first:
        core = re.sub(
            r"^(?:about\s+|有關|關於)", "", core, flags=re.I
        ).lstrip()
    if not last:
        core = re.sub(
            r"(?:\s+about|(?:相關)?的|相關)$", "", core, flags=re.I
        ).rstrip()
    return core if len(core) >= 2 else topic


def _number(word: str):
    """Match both numbers of a regular noun without changing its display."""
    if word.endswith(("ss", "us", "is")):
        return word
    if word.endswith("ies"):
        return word[:-3] + "(?:y|ies)"
    if word.endswith("y") and len(word) > 2 and word[-2] not in "aeiou":
        return word[:-1] + "(?:y|ies)"
    stem = word.removesuffix("s")
    if word.endswith(("ches", "shes", "xes", "zes", "oes")):
        return word[:-2] + "(?:es)?"
    if word.endswith(("ch", "sh", "x", "z")):
        return word + "(?:es)?"
    if len(stem) >= 4:
        return stem + "s?"
    return word


def _topic_pattern(topic: str, *, exact: bool = False):
    """Keep Han substrings but match whole Latin words at either edge."""
    pattern = re.escape(topic)
    if exact:
        pattern = pattern.replace(r"\ ", r"\s+")
    elif re.fullmatch("[a-z]+", topic):
        pattern = _number(topic)
    pattern = re.sub("['’]", "['’]", pattern)
    return re.compile(word_edges(topic, pattern))


def word_edges(topic: str, pattern: str):
    """A Han character can sit directly beside a Latin word."""
    word = rf"[^\W{HAN.pattern[1:-1]}]"
    if re.match(word, topic):
        pattern = f"(?<!{word})" + pattern
    if re.search(f"{word}$", topic):
        pattern += f"(?!{word})"
    return pattern


def phrase_pattern(phrase: str):
    """Match one ordered phrase, including inside a longer Han name."""
    return _topic_pattern(literal_text(phrase), exact=True)


def whole_quotation(text: str, quoted: Sequence[str]):
    """Whether the quotation covers the entire subject."""
    subject = literal_text(text)
    return any(literal_text(phrase) == subject for phrase in quoted)


class TopicPart(NamedTuple):
    """The words shown to the visitor and the test they must pass."""

    text: str
    exact: bool
    pattern: re.Pattern[str]


def _part(text: str, *, exact: bool = False):
    return TopicPart(
        text, exact, _topic_pattern(literal_text(text), exact=exact)
    )


def _parts(subject: str, quoted: Sequence[str]):
    """Keep quoted spans together, even when the planner dropped the marks."""
    if not quoted:
        yield from map(_part, subject.split())
        return
    folded = literal_text(subject)
    if len(folded) != len(subject):
        # Case folding can expand a letter, so offsets belong to folded text.
        subject = folded
    spans = []
    for phrase in quoted:
        pattern = phrase_pattern(phrase)
        spans.extend(match.span() for match in pattern.finditer(folded))
    start = 0
    for left, right in sorted(spans):
        if left < start:
            continue
        between = subject[start:left].split()
        if start:
            # 「空氣」和「品質」 needs both phrases, not the word between them.
            between = [w for w in between if not _JOINING.fullmatch(w)]
        yield from map(_part, between)
        yield _part(subject[left:right], exact=True)
        start = right
    yield from map(_part, subject[start:].split())


def topic_patterns(forms: Sequence[str], *, quoted: Sequence[str] = ()):
    """Match every part of one form, including its quoted phrases.

    A quotation covering the whole subject also binds its translation.
    """
    patterns = []
    whole = bool(forms and whole_quotation(forms[0], quoted))
    for index, form in enumerate(forms):
        text = unicodedata.normalize("NFKC", form).strip()
        if whole:
            parts = (_part(text, exact=True),)
        else:
            own = quoted if not index else ()
            subject = count_subject(_QUOTES.sub("", text), own)
            parts = tuple(_parts(phrase_core(subject, own), own))
        if parts:
            patterns.append(parts)
    return tuple(patterns)


def mentions_topic(
    doc: Mapping[str, Any], patterns: tuple[tuple[TopicPart, ...], ...]
):
    """Count a dataset once across both fields and all supplied forms."""
    fields = tuple(literal_text(doc[key]) for key in ("title", "notes"))
    words = tuple(_QUOTES.sub("", text) for text in fields)
    return any(
        all(
            any(
                part.pattern.search(text)
                for text in (fields if part.exact else words)
            )
            for part in form
        )
        for form in patterns
    )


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
    words = _WORD.findall(literal_text(text))
    return set(words).union(
        pair
        for word in words
        if _HAN.fullmatch(word)
        for pair in (word[i : i + 2] for i in range(len(word) - 1))
    )


def specific_terms(text: str):
    """Remove generic words, keeping even a single Chinese character."""
    return search_terms(_GENERIC_TERMS.sub(" ", literal_text(text)))


def subject_terms(text: str):
    return {
        term
        for term in specific_terms(text)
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


def column_words(text: str):
    """Keep order, code case and decimals, including beside Han text."""
    return tuple(_header_words(unicodedata.normalize("NFKC", text)))


def _column_parts(column: str):
    for word in column_words(column):
        if word == "pH":
            yield word
        else:
            yield from _CAMEL.split(word)


def column_search_text(contexts: Sequence[Mapping[str, Any]]) -> str:
    """Index each word once across CSV files, keeping its first spelling."""
    words: dict[str, str] = {}
    for context in contexts:
        for column in context["columns"]:
            for part in _column_parts(column):
                words.setdefault(part.casefold(), part)
    return " ".join(words.values())


def column_terms(words: Sequence[str]):
    """Use individual words and Han pairs only for partial matches."""
    terms: set[str] = set()
    for word in words:
        for part in (word, *_CAMEL.split(word)):
            term = literal_text(part)
            if len(term) < 2 or term in ENGLISH_WORDS:
                continue
            if _GENERIC_TERMS.fullmatch(term):
                continue
            if _HAN.fullmatch(term):
                terms.update(subject_terms(term))
            else:
                terms.add(term)
    return terms


def column_search_terms(name: str):
    """Find waterTempC by its whole name and by the words a card reads."""
    return search_terms(name) | column_terms(column_words(name))

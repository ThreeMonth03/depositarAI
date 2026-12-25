"""Tell the language of a record from its text."""

import re
import unicodedata
from collections.abc import Iterable
from typing import Optional

from .policy import InferredLanguage

_TEXT_TOKEN = re.compile(r"\S+")
_LINK = re.compile(r"(?:https?://|www\.)\S+", re.I)
_EMAIL = re.compile(r"\S+@\S+")


def _language_token(match: re.Match[str]):
    token = match[0]
    if _EMAIL.fullmatch(token):
        return " "
    return _LINK.sub(" ", token)


_LANGUAGE_ORDINAL = re.compile(r"第\s*\d+\s*[号號巻卷]")
_WORDS = re.compile(r"[a-z]+", re.I | re.ASCII)
# Distinct function words give stronger evidence than names or loanwords.
_ENGLISH_WORDS = frozenset(
    (
        *("the", "and", "of", "to", "in", "for", "with", "from", "by", "as"),
        *("is", "are", "was", "were", "has", "have", "this", "these"),
        *("those", "which", "each", "that", "their", "they", "its", "between"),
    )
)


def _english(text: str) -> bool:
    words = _WORDS.findall(text.lower())
    clues = [word for word in words if word in _ENGLISH_WORDS]
    return (
        len(words) >= 8
        and len(set(clues)) >= 4
        and len(clues) * 5 >= len(words)
    )


def _text_language(title: str, description: str) -> Optional[InferredLanguage]:
    """Infer Chinese from Han share or English from Latin prose."""
    title = _TEXT_TOKEN.sub(_language_token, title)
    description = _TEXT_TOKEN.sub(_language_token, description)
    text = title + " " + description
    letters = [unicodedata.name(char, "") for char in text if char.isalpha()]
    han = sum(name.startswith("CJK ") for name in letters)
    latin = sum(name.startswith("LATIN ") for name in letters)
    chinese = sum(name.startswith("BOPOMOFO ") for name in letters)
    # Kana, Hangul and other scripts make the language ambiguous. A short
    # Latin acronym is fine in Chinese prose, but a separate English passage
    # can indicate bilingual metadata even when it is a small share overall.
    if han + latin + chinese != len(letters):
        return None
    if (
        han >= 8
        and han * 100 >= len(letters) * 85
        and not (_english(title) or _english(description))
    ):
        return "zho"
    if latin and latin == len(letters) and _english(text):
        return "eng"
    return None


def _language_text_key(text: str):
    return "".join(char for char in text if char.isalpha()).casefold()


def _language_sample(text: str):
    return _LANGUAGE_ORDINAL.sub(" ", _TEXT_TOKEN.sub(_language_token, text))


def _distinct_language_text(title: str, values: Iterable[str]):
    seen = {_language_text_key(title)}
    for value in values:
        value = _language_sample(value)
        letters = _language_text_key(value)
        if letters and letters not in seen:
            seen.add(letters)
            yield value


def infer_language(
    title: str, description: str, others: Iterable[str]
) -> Optional[InferredLanguage]:
    """Use the other texts only if the title and description are too short."""
    if inferred := _text_language(title, description):
        return inferred
    title = _language_sample(title)
    supplement = list(_distinct_language_text(title, (description, *others)))
    inferred = _text_language(title, " ".join(supplement))
    # Several short Han labels can all be shared by Chinese and Japanese.
    if inferred == "zho" and not any(
        _text_language("", value) == "zho" for value in supplement
    ):
        return None
    return inferred

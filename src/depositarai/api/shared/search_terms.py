"""The words shared by catalog answers and the previews of CSV files."""

import re
import unicodedata

_WORD = re.compile(r"[a-z0-9]+|[\u3400-\u9fff]+")
_HAN = re.compile(r"[\u3400-\u9fff]+")


def search_terms(text: str):
    """Return the words of a text, and each pair of Chinese characters."""
    words = _WORD.findall(unicodedata.normalize("NFKC", text).casefold())
    return set(words).union(
        pair
        for word in words
        if _HAN.fullmatch(word)
        for pair in (word[i : i + 2] for i in range(len(word) - 1))
    )

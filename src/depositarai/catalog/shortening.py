"""Shorten a text without cutting through a word, a number or a link."""

import re

# What stands without a blank in a word, a number or a link: ASCII, Latin
# letters with the marks on them, dashes and the apostrophe.
_JOINED = "!-~\u00c0-\u036f\u1e00-\u1eff\u2010-\u2019"
_GOES_ON = re.compile(f"[{_JOINED}]")
# A word before one of these signs is complete, and so is a number before a
# comma. Before a bracket or a full stop, a number can be that of a list. Such
# as "12)", "2." or "(B)", it says nothing without the text after it.
_COMPLETE = re.compile(
    rf"(?<!\(\w)(?:[,;!?]|(?<![\d.])\.|(?<=[^\W\d_])[])])(?![{_JOINED}])"
)
_BEFORE = re.compile(f".*[^{_JOINED}]", re.DOTALL)
# The same within a text without blanks, such as a list of coordinates.
_BEFORE_PART = re.compile(r".*\w[^\w.-]")
# The rest of a number, which can have a sign between its digits, also a wide
# one, and the text before such a number.
_SAME_NUMBER = re.compile(r"(?<=\d)[.,．，]?\d|(?<=\d[.,．，])\d")
_BEFORE_NUMBER = re.compile(r".*[^\d.,．，]", re.DOTALL)


def cut_text(text: str, length: int) -> str:
    """Return the start of a text, up to this number of characters.

    It stops before a word, a number or a link that doesn't fit, and only
    cuts one that begins the text. Chinese and Thai have no blanks between
    words, so such a text can end after any character.
    """
    start = text[:length]
    if _GOES_ON.match(text, length) and not _COMPLETE.match(text, length):
        before = _BEFORE.match(start) or _BEFORE_PART.match(start)
        start = before[0] if before else start
    if _SAME_NUMBER.match(text, len(start)):
        before = _BEFORE_NUMBER.match(start)
        start = before[0] if before else start
    return start.rstrip() or text[:length]

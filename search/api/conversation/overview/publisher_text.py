"""Remove contact details and leading notices from publisher evidence."""

import re
import unicodedata
from bisect import bisect_left, bisect_right
from itertools import accumulate

# Fold full-width forms for matching while preserving retained characters.
_WIDE_ASCII = {code: code - 0xFEE0 for code in range(0xFF01, 0xFF5F)}
_HOST_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_HOST = rf"{_HOST_LABEL}(?:\.{_HOST_LABEL})*"
_LOCAL = r"[a-z0-9!#$%&'*+/=?^_`{|}~.-]"
_SPACE = r"[^\S\r\n]"
_DOTTED_HOST = rf"{_HOST_LABEL}\.{_HOST}"
_EMAIL = (
    rf"{_LOCAL}{{1,64}}(?:@{_HOST}|"
    rf"{_SPACE}+@{_SPACE}*{_DOTTED_HOST}|@{_SPACE}+{_DOTTED_HOST})"
)
_URL_CHAR = r"[^\s<>\"'「」『』【】\[\]()，。！？、；：]"
_URL_TAIL = rf"(?:{_URL_CHAR}|\({_URL_CHAR}*\))*"
_WEB_CONTACT = re.compile(
    rf"(?<![a-z0-9_.+-])(?:[a-z][a-z0-9+.-]*://"
    rf"{_SPACE}*(?:\[[a-z0-9:.%_-]+\])?{_URL_TAIL}"
    rf"|www\.{_HOST}(?:[/:?#]{_URL_TAIL})?"
    rf"|mailto:{_EMAIL}(?:\?{_URL_TAIL})?"
    rf"|(?:tel|sms):\+[0-9]{_URL_TAIL}|{_EMAIL})",
    re.IGNORECASE,
)
_TRAILING_PUNCTUATION = ".,!?;:"

_DASH = r"\-‐‑‒–—"
_PHONE_LABEL = (
    r"電話|手機|市話|傳真|專線|洽詢|Tel|Phone|Mobile|Fax|Call|WhatsApp|LINE"
)
_NUMBER_END = rf"(?![a-z0-9_]|[./{_DASH}][a-z0-9_])"
_PHONE = re.compile(
    rf"(?<![a-z0-9_])(?:{_PHONE_LABEL})[ \t]*(?:[:.={_DASH}][ \t]*)?"
    rf"(?P<bare>[0-9]{{8,11}}){_NUMBER_END}"
    rf"|(?<![a-z0-9_./+{_DASH}])(?:\+[ \t]*[1-9]|\(?[0-9])"
    rf"(?:[ \t.(){_DASH}]*[0-9]){{6,}}{_NUMBER_END}",
    re.IGNORECASE | re.ASCII,
)
_YEAR = r"[12][0-9]{3}"
_DATE = rf"{_YEAR}-[0-9]{{2}}(?:-[0-9]{{2}})?"
_ISBN_SEP = rf"[ \t{_DASH}]"
_ISBN_DIGIT = rf"[0-9]{_ISBN_SEP}?"
_PHONE_EXEMPT = re.compile(
    rf"(?<![a-z0-9_./+{_DASH}])(?:{_DATE}"
    rf"(?:[ \t]*[{_DASH}]?[ \t]*(?:{_DATE}|{_YEAR}))?"
    rf"|{_YEAR}[ \t]*[{_DASH}][ \t]*(?:{_DATE}|{_YEAR})){_NUMBER_END}"
    rf"|(?<![a-z0-9_])ISBN(?:-(?:10|13))?[ \t]*:?[ \t]*"
    rf"(?:(?:{_ISBN_DIGIT}){{12}}[0-9]|(?:{_ISBN_DIGIT}){{9}}[0-9X]"
    rf"|[0-9]+(?:[{_DASH}][0-9]+)*){_NUMBER_END}"
    rf"|(?<![a-z0-9_./+{_DASH}])97[89]{_ISBN_SEP}"
    rf"(?:{_ISBN_DIGIT}){{9}}[0-9]{_NUMBER_END}"
    r"|(?<![a-z0-9_])(?:[ep]-?)?ISSN(?:-L)?[ \t]*(?:\([a-z]+\)[ \t]*)?"
    rf":?[ \t]*[0-9]{{4}}[{_DASH}]?[0-9]{{3}}[0-9X]{_NUMBER_END}",
    re.IGNORECASE | re.ASCII,
)
_GROUPED_COUNT = re.compile(r"[0-9]{1,3}(?:[ .][0-9]{3})+")
_DECIMALS = re.compile(r"\+?[0-9]+\.[0-9]+(?:[ \t]+[0-9]+\.[0-9]+)*")
_DOTTED_PHONE = re.compile(r"[0-9]{2,4}\.[0-9]{3,4}\.[0-9]{4}")
_COUNT_RANGE = re.compile(rf"[0-9]+[ \t]*[{_DASH}][ \t]*[0-9]+")
_COUNT_UNIT = re.compile(
    r"\s*(?:records?\b|rows?\b|entries\b|observations?\b|samples?\b"
    r"|[筆笔件組组項项點点行列])",
    re.IGNORECASE,
)

_HAN_LABEL = (
    r"(?:公告|本站公告|網站公告|系統公告|重要公告|通知|重要通知|系統通知|"
    r"維護通知|系統維護通知|最新消息)"
)
_ENGLISH_LABEL = (
    r"(?:(?:(?:site|system|important|service)\s+)?notice|announcement|"
    r"service\s+update)"
)
_NOTICE_SYMBOLS = r"※⚠★■●\ufe0f"
# List and quote markers may precede a heading or a label.
_BLOCK_MARKERS = re.compile(
    r"\s*(?:(?:>|(?:[-+*•]|[0-9]{1,3}[.)])(?=\s))\s*)*"
)
_HEADING = re.compile(rf"^\s*(?:[{_NOTICE_SYMBOLS}]\s*)*#{{1,6}}(?=\s|$)")
_NOTICE_SEPARATOR = rf"[:|、,;{_DASH}]"
_NOTICE_CLOSE = rf"[)\]】〕〉》」』}}{_NOTICE_SYMBOLS}]"
_NOTICE_STOP = r"[.。!?](?=\s|$)|$"
# "Notice period" and "Notice-based" are ordinary English phrases, so a bare
# English label needs punctuation, emphasis or a following capital letter.
_NOTICE_LABEL = re.compile(
    rf"^\s*(?:[{_NOTICE_SYMBOLS}*_\[(【〔〈《「『{{]\s*)*(?:"
    rf"{_HAN_LABEL}(?:(?:{_NOTICE_CLOSE}|[*_])*"
    rf"(?:\s*{_NOTICE_SEPARATOR}|\s|{_NOTICE_STOP})|{_NOTICE_CLOSE})"
    rf"|{_ENGLISH_LABEL}(?:(?:{_NOTICE_CLOSE}|[*_])*"
    rf"(?:\s*[:|、,;–—]|\s+[{_DASH}]|[{_DASH}]\s|{_NOTICE_STOP})"
    rf"|{_NOTICE_CLOSE}|[*_]+\s)"
    r"|(?:site|system|important|service)\s+notice\s+(?-i:[A-Z]))",
    re.IGNORECASE,
)
_HEADING_TAIL = re.compile(
    rf"(?:[\s*_]|{_NOTICE_SEPARATOR}|{_NOTICE_CLOSE})*(?:#+\s*)?"
)
_SENTENCE_END = re.compile(
    r"[。！？!?]+|(?<!\b[a-z])(?<!\bet al)(?<!\bSept)"
    r"(?<!\b(?:Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Oct|Nov|Dec))\.(?=\s|$)",
    re.IGNORECASE,
)


def _is_phone(match):
    if match["bare"]:
        return True
    value = match[0]
    if _DECIMALS.fullmatch(value):
        return False
    if value.startswith("+"):
        return True
    if sum(char.isdigit() for char in value) < 8 or value.isdigit():
        return False
    if _GROUPED_COUNT.fullmatch(value):
        return False
    if "." in value:
        return bool(_DOTTED_PHONE.fullmatch(value))
    return not (
        _COUNT_RANGE.fullmatch(value)
        and _COUNT_UNIT.match(match.string, match.end())
    )


def _phone_spans(text, start, stop):
    for exempt in _PHONE_EXEMPT.finditer(text, start, stop):
        yield from _phone_matches(text, start, exempt.start())
        start = exempt.end()
    yield from _phone_matches(text, start, stop)


def _phone_matches(text, start, stop):
    for match in _PHONE.finditer(text, start, stop):
        if _is_phone(match):
            yield match.span("bare") if match["bare"] else match.span()


def _contact_spans(text):
    start = 0
    for match in _WEB_CONTACT.finditer(text):
        first = match.start()
        yield from _phone_spans(text, start, first)
        start = first + len(match[0].rstrip(_TRAILING_PUNCTUATION))
        yield first, start
    yield from _phone_spans(text, start, len(text))


def _contact_characters(text):
    return [unicodedata.normalize("NFKC", char) for char in text]


def _remove_contacts(text):
    characters = _contact_characters(text)
    # Compatibility characters can expand. Map detected spans back to the
    # original text so the retained fields keep their characters and width.
    offsets = list(accumulate(map(len, characters), initial=0))
    parts = []
    start = 0
    for first, end in _contact_spans("".join(characters)):
        left = bisect_right(offsets, first) - 1
        parts.extend((text[start:left], " "))
        start = bisect_left(offsets, end)
    parts.append(text[start:])
    return "".join(parts)


def has_contact(text):
    """Recognize the same contacts that are removed from publisher fields."""
    spans = _contact_spans("".join(_contact_characters(text)))
    return next(spans, None) is not None


def without_contacts(text):
    """Remove contacts and collapse spacing in a publisher field."""
    return " ".join(_remove_contacts(text).split())


def _line_sentences(line):
    start = 0
    for end in _SENTENCE_END.finditer(line):
        yield line[start : end.end()]
        start = end.end()
    yield line[start:]


def _notice_line(line):
    line = line.translate(_WIDE_ASCII)
    return line[_BLOCK_MARKERS.match(line).end() :]


def _notice_content(line):
    heading = _HEADING.match(line)
    return line[heading.end() :] if heading else line


def _starts_with_notice(sentence):
    return _NOTICE_LABEL.match(_notice_content(_notice_line(sentence)))


def _without_notices(text):
    skip_paragraph = False
    for line in text.splitlines():
        normalized = _notice_line(line)
        if not normalized.strip() or _HEADING.match(normalized):
            skip_paragraph = False
        if skip_paragraph:
            continue
        content = _notice_content(normalized)
        label = _NOTICE_LABEL.match(content)
        if label and _HEADING_TAIL.fullmatch(content[label.end() :]):
            skip_paragraph = True
            continue
        yield "".join(
            " " if _starts_with_notice(sentence) else sentence
            for sentence in _line_sentences(_remove_contacts(line))
        )


def clean_publisher_text(text, limit=None):
    """Remove contacts and labelled notices from publisher evidence."""
    retained = " ".join(_without_notices(text))
    return without_contacts(" ".join(retained.split())[:limit])

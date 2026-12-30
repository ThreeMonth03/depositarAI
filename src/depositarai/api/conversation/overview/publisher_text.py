"""Remove contact details and leading notices from publisher evidence."""

import re
import unicodedata
from bisect import bisect_left, bisect_right
from itertools import accumulate

from depositarai.api.retrieval.card_text import link_labels
from depositarai.catalog.shortening import cut_text

# Fold full-width forms for matching while preserving retained characters.
_WIDE_ASCII = {code: code - 0xFEE0 for code in range(0xFF01, 0xFF5F)}
_HOST_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_HOST = rf"{_HOST_LABEL}(?:\.{_HOST_LABEL})*"
_LOCAL = r"[a-z0-9!#$%&'*+/=?^_`{|}~.-]"
_SPACE = r"[^\S\r\n]"
_DOTTED_HOST = rf"{_HOST}\.[a-z](?:[a-z0-9-]{{0,61}}[a-z0-9])"
_EMAIL = (
    rf"{_LOCAL}{{1,64}}(?:@{_DOTTED_HOST}|"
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
# The model reads at most 600 characters. The filters are slow on long texts.
_MAX_SOURCE_CHARS = 4000
_MAX_LABEL_CHARS = 500

_DASH = r"\-‐‑‒–—"
_PHONE_LABEL = (
    r"電話|手機|市話|傳真|專線|洽詢|Tel|Phone|Mobile|Fax|Call|WhatsApp"
)
_NUMBER_START = rf"(?<![a-z0-9_./+{_DASH}])"
_NUMBER_END = rf"(?![a-z0-9_]|[./{_DASH}][a-z0-9_])"
_YEAR_RANGE = (
    rf"(?:19|20)[0-9]{{2}}[ \t{_DASH}]+"
    r"(?:(?:19|20)[0-9]{2}|[01][0-9])(?![0-9]{2})"
)
# Dates, parcel numbers and counts fill catalog text. Without a label, only the
# written forms of international, Taiwanese and US numbers are phones.
_PHONE = re.compile(
    rf"(?<![a-z0-9_])(?:(?:{_PHONE_LABEL})"
    r"(?:號碼|号码|[ \t]+(?:number|no\.?))?"
    rf"[ \t]*(?:(?:[:.={_DASH}]|is\b|為|是)[ \t]*)?(?!{_YEAR_RANGE})"
    rf"(?P<labelled>(?![0-9]{{12}})\+?\(?[0-9]"
    rf"(?:[ \t.(){_DASH}]?[ \t]?[0-9]){{7,11}})"
    rf"|LINE[ \t]*(?:[:.={_DASH}][ \t]*)?(?P<line>[0-9]{{8,11}})){_NUMBER_END}"
    rf"|{_NUMBER_START}(?:"
    rf"\+[ \t]*[1-9](?:[ \t(){_DASH}]*[0-9]){{7,14}}"
    rf"|(?:\(0[2-8][0-9]{{0,2}}\)|0[2-8][0-9]{{0,2}}[ \t{_DASH}])[ \t]?"
    rf"[2-9][0-9]{{2,3}}[ \t.{_DASH}]?[0-9]{{3,4}}"
    rf"|(?:09[0-9]{{2}}|0800)[ \t{_DASH}]?[0-9]{{3}}[ \t{_DASH}]?[0-9]{{3}}"
    rf"|(?:\+?1[ .{_DASH}]?)?"
    rf"(?:\([2-9][0-9]{{2}}\)[ \t]?|[2-9][0-9]{{2}}[.{_DASH}])"
    rf"[0-9]{{3}}[.{_DASH}][0-9]{{4}}){_NUMBER_END}",
    re.IGNORECASE | re.ASCII,
)

_HAN_LABEL = (
    r"(?:公告|本站公告|網站公告|系統公告|重要公告|通知|重要通知|系統通知|"
    r"維護通知|系統維護通知|最新消息)"
)
_ENGLISH_LABEL = (
    r"(?:(?:(?:site|system|important|service)\s+)?notice|announcement|"
    r"service\s+update)"
)
# Shapes, dingbats and emoji that may follow a label.
_NOTICE_SYMBOLS = r"※\u25a0-\u27bf\u2b00-\u2bff\ufe0f\U0001f000-\U0001faff"
# List and quote markers may precede a heading or a label.
_BLOCK_MARKERS = re.compile(
    r"\s*(?:(?:>|(?:[-+*•]|[0-9]{1,3}[.)])(?=\s))\s*)*"
)
_HEADING = re.compile(r"^[^\w#]*#{1,6}(?=\s|$)")
_NOTICE_SEPARATOR = rf"[:|!{_DASH}]"
_NOTICE_CLOSE = rf"[)\]】〕〉》」』}}{_NOTICE_SYMBOLS}]"
_NOTICE_STOP = r"[.。!?](?=\s|$)|$"
# "Notice period" and "Notice-based" are ordinary English phrases, so a bare
# English label needs punctuation or emphasis.
_NOTICE_LABEL = re.compile(
    r"^[\W_]*(?:"
    rf"{_HAN_LABEL}(?:(?:{_NOTICE_CLOSE}|[*_])*"
    rf"(?:\s*{_NOTICE_SEPARATOR}|\s|{_NOTICE_STOP})|{_NOTICE_CLOSE})"
    rf"|{_ENGLISH_LABEL}(?:(?:{_NOTICE_CLOSE}|[*_])*"
    rf"(?:\s*[:|!–—{_NOTICE_SYMBOLS}]|\s+[{_DASH}]|[{_DASH}]\s|{_NOTICE_STOP})"
    rf"|{_NOTICE_CLOSE}|[*_]+\s)"
    r"|(?:important|system)\s+notice\s+(?-i:[A-Z][a-z]*\s+[a-z]))",
    re.IGNORECASE,
)
# File names, columns and tags often start with these words as ordinary terms.
_FIELD_NOTICE = re.compile(
    r"^[\W_]*"
    rf"(?:{_HAN_LABEL}|{_ENGLISH_LABEL})(?:{_NOTICE_CLOSE}|[*_\s])*[:!–—―]",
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


def _phone_spans(text: str, start: int, stop: int):
    for match in _PHONE.finditer(text, start, stop):
        yield match.span(match.lastgroup or 0)


def _contact_spans(text: str):
    start = 0
    for match in _WEB_CONTACT.finditer(text):
        first = match.start()
        yield from _phone_spans(text, start, first)
        start = first + len(match[0].rstrip(_TRAILING_PUNCTUATION))
        yield first, start
    yield from _phone_spans(text, start, len(text))


def _contact_characters(text: str):
    return [unicodedata.normalize("NFKC", char) for char in text]


def _remove_contacts(text: str):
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


def has_contact(text: str):
    """Recognize the same contacts that are removed from publisher fields."""
    spans = _contact_spans("".join(_contact_characters(text)))
    return next(spans, None) is not None


def without_contacts(text: str):
    """Remove contacts and collapse spacing in a publisher field."""
    return " ".join(_remove_contacts(text).split())


def _line_sentences(line: str):
    start = 0
    for end in _SENTENCE_END.finditer(line):
        sentence = line[start : end.end()]
        # "Notice!" introduces the sentence after it.
        if end[0][0] in "!！" and _is_notice_heading(_notice_line(sentence)):
            continue
        yield sentence
        start = end.end()
    yield line[start:]


def _notice_line(line: str):
    return _BLOCK_MARKERS.sub("", line.translate(_WIDE_ASCII), count=1)


def _notice_content(line: str):
    heading = _HEADING.match(line)
    return line[heading.end() :] if heading else line


def _starts_with_notice(sentence: str):
    return _NOTICE_LABEL.match(_notice_content(_notice_line(sentence)))


def _is_notice_heading(line: str):
    label = _NOTICE_LABEL.match(_notice_content(line))
    return label and _HEADING_TAIL.fullmatch(label.string[label.end() :])


def _without_notices(text: str):
    skip_paragraph = False
    for line in text.splitlines():
        normalized = _notice_line(line)
        if not normalized.strip() or _HEADING.match(normalized):
            skip_paragraph = False
        if skip_paragraph:
            continue
        if _is_notice_heading(normalized):
            skip_paragraph = True
            continue
        yield "".join(
            " " if _starts_with_notice(sentence) else sentence
            for sentence in _line_sentences(_remove_contacts(line))
        )


def _shortened(text: str, limit: int | None):
    """A part of a number would count as evidence for another number."""
    text = without_contacts(text)
    return text if limit is None else cut_text(text, limit)


def clean_publisher_text(text: str, limit: int | None = None):
    """Remove contacts and labelled notices from publisher evidence."""
    retained = " ".join(_without_notices(text[:_MAX_SOURCE_CHARS]))
    return _shortened(retained, limit)


def clean_description(text: str, limit: int | None = None):
    """Read link labels before contact removal and truncation."""
    return clean_publisher_text(link_labels(text[:_MAX_SOURCE_CHARS]), limit)


def clean_publisher_label(text: str, limit: int | None = _MAX_LABEL_CHARS):
    """Clean a short field: a file name, column, tag, title or publisher."""
    text = text[:_MAX_SOURCE_CHARS]
    if _SENTENCE_END.search(text):
        return clean_publisher_text(text, limit)
    if _FIELD_NOTICE.match(_notice_line(text)):
        return ""
    return _shortened(text, limit)

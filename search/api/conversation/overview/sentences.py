"""Write each summary sentence from catalog facts and the model's words.

The model explains what a dataset holds. The code writes the title, period
and formats from the catalog, so only the explanation needs a check: its
source, language, contact details, markup, and its numbers and names.
"""

import calendar
import json
import logging
import re
import unicodedata
from collections import Counter
from typing import Any, Literal

from pydantic import BaseModel, ValidationError

from search.catalog.formats import canonical_format

from ...retrieval.metadata import coverage_status
from ...shared.stages import current_trace
from ..public_replies import MAX_OVERVIEW_SENTENCE_CHARS
from .publisher_text import clean_publisher_label, has_contact

LOGGER = logging.getLogger("uvicorn.error.overview")

MAX_SENTENCES = 3
MAX_EXPLANATION_CHARS = 200
# Names in another script that one explanation may copy from the record.
MAX_NAMES = 2
MAX_NAME_CHARS = 20
MAX_FORMATS = 3
# False: an English summary gives a Chinese record no explanation.
EXPLAINS_CHINESE_RECORDS_IN_ENGLISH = True
# About one line of the summary panel. The card shows the whole title.
_TITLE_COLUMNS = 80

# A Latin word, which may have digits as in PM2.5, COVID-19 or SM4BAT-FS.
_WORD = r"(?<![A-Za-z0-9])(?<![A-Za-z0-9][.-])[A-Za-z](?:[.-]?[A-Za-z0-9])*"
# A calendar date in Chinese, a number with its separators and unit as in
# 1,000 or 5km, or a run of Chinese numerals as in 十七世紀.
_NUMERAL = "[〇○零一二三四五六七八九十廿卅百千萬兩]"
_NUMBER = re.compile(
    rf"(?P<word>{_WORD})"
    r"|(?P<date>(?:民國\s*\d+|(?<!\d)\d{4})\s*年"
    r"(?:\s*\d+\s*月(?:\s*\d+\s*日)?)?)"
    rf"|\d+(?:[.,:/]\d+|-?[A-Za-z0-9]+)*|{_NUMERAL}{{2,}}"
)
_NUMBER_NAMES = (
    "two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|"
    "fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty",
    "二|三|四|五|六|七|八|九|十|十一|十二|十三|十四|十五|十六|十七|"
    "十八|十九|二十",
    "兩",
)
_NUMBER_WORDS = {
    word: str(number)
    for names in _NUMBER_NAMES
    for number, word in enumerate(names.split("|"), 2)
}
# A number in an explanation, in digits or words, with its sign and what it
# counts. "One" and 一 are also articles, and 第三 is a name.
_QUANTITY = re.compile(
    r"(?P<number>(?:(?<![A-Za-z\d)])[-\u2212+±]\s*|\b(?:minus|plus)\s+|負|零下)?"
    r"(?:(?<![A-Za-z])\.?\d+(?:[.,:/~–-]\d+)*"
    rf"|\b(?:{_NUMBER_NAMES[0]}"
    r"|(?:thir|for|fif|six|seven|eigh|nine)ty"
    r"|(?:hundred|thousand|million|dozen)s?)\b"
    rf"|(?<!第)(?<!{_NUMERAL})(?!一(?!{_NUMERAL})){_NUMERAL}+))"
    r"(?=[\s-]*(?P<unit>[°%‰]?[A-Za-z]+\d*|[%‰]|[\u3400-\u9fff]{1,2})?)"
    rf"|(?P<name>{_WORD})",
    re.IGNORECASE,
)
# The mark for a left-out number, as the model copies it.
_MARK = re.compile(r"\[\s*\?\s*\]|\?")
# A comma or semicolon, but not the comma in 1,250.
_CLAUSE_END = re.compile(r"(?<!\d)[,，;；]|[,，;；](?!\d)|$")
# Where a phrase of an English clause starts.
_PHRASE = re.compile(
    r"(?:[,;]\s[a-z]+)?\s(?:across|along|around|at|by|for|from|in|near|of|on"
    r"|to|with)\s|[,;(](?!\d)"
)
# An opening bracket without its end reads like a mistake.
_OPEN_BRACKET = re.compile(r"\s*(?<=.)[(（][^)）]*$")
_NAME = re.compile(r"\w+(?:(?:[-·‧・]|\.(?=\d))\w+)*")
_YEAR = re.compile(r"(?<!\d)(?:1[5-9]|20)\d\d(?!\d)")
_MARKUP = re.compile(
    r"[<>`|#*@\[\]{}\\?]|\.\.|://|(?<![a-z0-9])[a-z0-9-]{2,}\.[a-z]{2,}",
    re.IGNORECASE | re.ASCII,
)
# Controls, bidirectional overrides, private use and unassigned characters.
_HIDDEN = frozenset({"Cc", "Cf", "Co", "Cs", "Cn"})
_HAN = re.compile(r"[\u3400-\u9fff\U00020000-\U0003ffff]")
_LATIN = re.compile(r"[A-Za-z\u00c0-\u024f\u1e00-\u1eff]+")
_LONG_LATIN_WORD = re.compile(r"[^\W\d_]{4,}")
# Inside a title, marks that look like the quotes around it.
_TITLE_QUOTES = str.maketrans(
    '“”„‟"＂″〝〞〟❝❞〈〉\u2329\u232a⟨⟩❬❭', "‘’‘‘''’‘’’‘’「」「」「」「」"
)


class _Draft(BaseModel, strict=True):
    """One entry of the model's reply. Its source is checked separately."""

    source: Any = None
    contains: str
    match: Literal["yes", "partly", "no"]


def without_numbers(value, limit=None):
    """Leave the numbers out of nested model input, and shorten long texts.

    The model cannot copy a date, a count or a measured value that it never
    reads. A mark takes the place of all but whole dates.
    """
    if isinstance(value, str):
        return _NUMBER.sub(
            lambda match: match["word"] or ("" if match["date"] else "[?]"),
            _normal(value),
        )[:limit]
    if isinstance(value, list):
        return [without_numbers(item, limit) for item in value]
    if isinstance(value, dict):
        return {
            key: without_numbers(item, limit) for key, item in value.items()
        }
    return value


def absent_words(request, dataset):
    """Return the parts of a request that a record in its script lacks.

    The model takes them for contents of the dataset unless it is told.
    Across languages the comparison says nothing, so the result is empty.
    """
    record = _normal(json.dumps(dataset, ensure_ascii=False)).casefold()
    request = _normal(request).casefold()
    if not _HAN.search(record):
        words = re.findall(r"[^\W\d_]{3,}", _HAN.sub(" ", request))
        return [
            word
            for word in words
            if not re.search(rf"(?<![^\W_]){word.rstrip('s')}", record)
        ]
    absent = []
    for run in re.findall(rf"{_HAN.pattern}{{2,}}", request):
        pairs = map("".join, zip(run, run[1:]))
        gaps = "".join(pair if pair not in record else " " for pair in pairs)
        # Neighbouring pairs share a character: 地籍, 籍圖 is 地籍圖.
        absent += [gap[::2] + gap[-1] for gap in gaps.split()]
    return absent


def _normal(text):
    """Give compatibility characters and hyphens one form."""
    text = unicodedata.normalize("NFKC", text)
    return text.replace("\u2010", "-").replace("\u2011", "-")


def checked_sentences(
    drafts, datasets, request, *, english, confirmed_sources=None
):
    """Compose the shown sentences from the model's drafts.

    Record each draft's verdict in the trace and log the counts.

    :param drafts: the model's list of described datasets, best first.
    :param datasets: the catalog facts of the datasets, in source order.
    :param request: the person's request. Its names and formats may be shown.
    :param confirmed_sources: the datasets that meet all applied conditions,
        or None when there were no conditions. They come first, and one of
        them must be shown.
    :return: at most three ``{"text", "sources"}`` sentences. When the model
        found no match, one sentence that describes the closest. A match
        without an explanation is named with its catalog facts.
    """
    checked = []
    used = set()
    for draft in drafts:
        reason = _entry_rejection(draft, len(datasets), used)
        if reason is None:
            used.add(draft["source"])
            record = datasets[draft["source"] - 1]
            text, reason = _checked(draft, record, request, english)
            draft = draft | {"contains": text}
        checked.append((draft, reason))
    shown, closest = _select(checked, confirmed_sources)
    _record_verdicts(checked, shown)
    return [
        {
            "text": sentence(
                datasets[draft["source"] - 1],
                None if reason else draft["contains"],
                request,
                english=english,
                closest=closest,
            ),
            "sources": [draft["source"]],
        }
        for draft, reason in shown
    ]


def _select(checked, confirmed_sources):
    """Choose the drafts to show, and whether the one is only the closest.

    A draft with a reason has no text to show. Its dataset is only named.
    """
    confirmed = confirmed_sources or ()

    def rank(item):
        source, match = item[0]["source"], item[0]["match"]
        # The reranker decides between datasets with the same verdict.
        return source not in confirmed, match == "no", match != "yes", source

    def matches(item):
        return item[0]["match"] != "no" or (item[1] and not rank(item)[0])

    invalid = ("invalid_sentence", "invalid_sources")
    ranked = sorted((x for x in checked if x[1] not in invalid), key=rank)
    closest = [x for x in ranked if not matches(x) and not x[1]][:1]
    for shown in (list(filter(matches, ranked)), closest):
        if shown and (confirmed_sources is None or not rank(shown[0])[0]):
            return shown[:MAX_SENTENCES], shown is closest
    return [], False


def _entry_rejection(draft, count, used):
    try:
        source = _Draft.model_validate(draft).source
    except ValidationError:
        return "invalid_sentence"
    if type(source) is int and 1 <= source <= count and source not in used:
        return None
    return "invalid_sources"


def _checked(draft, record, request, english):
    """Return the part of an explanation to show, and why there is none."""
    fields = _fields(record)
    if english and not (
        EXPLAINS_CHINESE_RECORDS_IN_ENGLISH or _is_english(" ".join(fields))
    ):
        return "", "wrong_language"
    whole = _MARK.sub("", _normal(draft["contains"]))
    text = _supported_part(draft["contains"], fields, request, english)
    if (
        not 1 <= len(text) <= MAX_EXPLANATION_CHARS
        or any(unicodedata.category(char) in _HIDDEN for char in whole)
        or _MARKUP.search(whole)
        or has_contact(whole)
        # A record can dictate a text. The model's own words differ from it.
        or _letters(text) in _letters(" ".join(fields))
    ):
        return text, "invalid_text"
    in_language = _is_english(text) if english else _HAN.search(text)
    return text, None if in_language else "wrong_language"


def _is_english(text):
    latin = _LONG_LATIN_WORD.findall(_HAN.sub(" ", text))
    # An English sentence about a Chinese record can have long names.
    return len(latin) > len(_HAN.findall(text)) / 4


def _fields(value):
    if isinstance(value, str):
        return [_normal(value)]
    if isinstance(value, dict):
        value = list(value.values())
    items = value if isinstance(value, list) else []
    return [field for item in items for field in _fields(item)]


def _supported_part(text, fields, request, english):
    """End a text before the first clause with a detail it may not state."""
    if english:
        text = _before_own_names(text, [*fields, request])
    listed = {item for field in fields for item in _quantities(field)}
    # A unit differs across languages. There, a number that the model reads
    # as a word counts beside any unit.
    listed |= {
        (number, None)
        for number, unit in listed
        if number in _NUMBER_WORDS.values()
        and bool(_HAN.match(unit)) == english
    }
    start = 0
    for end in _CLAUSE_END.finditer(text):
        part = _normal(text[: end.start()])
        if (
            "?" in part
            or _names_format(part)
            or any(
                listed.isdisjoint({(number, unit), (number, None)})
                for number, unit in _quantities(part)
            )
            or not _names_are_listed(part, fields, english)
        ):
            return text[:start]
        start = end.start()
    return text


def _quantities(text):
    """Yield each number with what it counts, and each name with a digit."""
    for match in _QUANTITY.finditer(text):
        if number := match["number"]:
            number = "".join(number.split()).casefold()
            unit = match["unit"] or ""
            yield _NUMBER_WORDS.get(number, number), unit.casefold()
        elif any(map(str.isdigit, match["name"])):
            yield match["name"], ""


def _names_format(text):
    return "separated values" in text.casefold() or any(
        canonical_format(word) or canonical_format(word.removesuffix("s"))
        for word in re.findall(r"[A-Za-z0-9]+", text)
    )


def _names_are_listed(text, fields, english):
    """Whether the names in another script are few, short and copied."""
    # A number with its unit is no name.
    text = _QUANTITY.sub(lambda match: match["name"] or "\n", text)
    others = "".join(
        "\n" if _own_character(char, english) else char for char in text
    )
    names = {
        re.sub(r"^[\W_]+|[\W_]+$", "", part)
        for part in others.split("\n")
        if any(map(str.isalpha, part))
    }
    return len(names) <= MAX_NAMES and all(
        len(name) <= MAX_NAME_CHARS
        and _NAME.fullmatch(name)
        and any(name in field for field in fields)
        for name in names
    )


def _before_own_names(text, sources):
    """End a text before a phrase with a name of the model's own spelling."""
    known = {word.casefold() for word in _LATIN.findall(" ".join(sources))}
    for name in _LATIN.finditer(text):
        if name[0][0].isupper() and name[0].casefold() not in known:
            starts = [m.start() for m in _PHRASE.finditer(text[: name.end()])]
            text = text[: starts[-1]] if starts else ""
            # "Covers data" says nothing.
            return text if len(text.split()) > 2 else ""
    return text


def _own_character(char, english):
    if english:
        return _LATIN.match(char)
    # Big5 has the characters of Traditional Chinese and no simplified form.
    return char == "、" or _HAN.match(char) and char.encode("big5", "ignore")


def _verdicts(checked, shown):
    """Pair each draft with its verdict, in the order of the reply."""
    for draft, reason in shown:
        yield draft, "metadata_fallback" if reason else "kept"
    full = len(shown) == MAX_SENTENCES
    limit = "sentence_limit" if full else "no_confirmed_source"
    for draft, reason in checked:
        if reason:
            yield draft, reason
        elif (draft, reason) not in shown:
            yield draft, "no_match" if draft["match"] == "no" else limit


def _record_verdicts(checked, shown):
    verdicts = list(_verdicts(checked, shown))
    if (trace := current_trace.get()) is not None:
        trace.overview_input(checked)
        for draft, verdict in verdicts:
            source = draft.get("source") if type(draft) is dict else None
            trace.overview_candidate([source], verdict)
    removed = Counter(verdict for _, verdict in verdicts)
    del removed["kept"], removed["metadata_fallback"]
    event = {
        "event": "overview_validation",
        "input_sentences": len(checked),
        "kept_sentences": sum(not reason for _, reason in shown),
        "removed_by_reason": removed,
    }
    LOGGER.info("%s", json.dumps(event, separators=(",", ":")))


def _letters(text):
    """A text without the spaces, punctuation and case it is written with."""
    return "".join(filter(str.isalnum, _normal(text).casefold()))


def sentence(dataset, explanation, request, *, english, closest=False):
    """Compose one shown sentence.

    :param explanation: the model's words, or None to name the dataset only.
    :param closest: whether to call the dataset the closest match. The model
        often misses a match that the reranker found, so the sentence never
        says that none matches.
    """
    title = _short_title(dataset["title"])
    text = _explanation(explanation or "", title, english)
    text = _with_title(title, text, closest, english)
    facts = _facts(dataset, request, english)
    # The API limits a sentence. The last facts are the least useful.
    while len(text + _tail(facts, english)) > MAX_OVERVIEW_SENTENCE_CHARS:
        facts.pop()
    return text + _tail(facts, english)


def _with_title(title, text, closest, english):
    if english:
        name = f"“{title}”" if title else "this dataset"
        if closest:
            return f"The closest match is {name}, which {text}"
        return f"{name[0].upper()}{name[1:]} {text}".rstrip()
    name = f"〈{title}〉" if title else "這個資料集"
    return f"最接近的是{name}，{text}" if closest else name + text


def _tail(facts, english):
    if english:
        return f" ({', '.join(facts)})." if facts else "."
    return f"（{'，'.join(facts)}）。" if facts else "。"


def _explanation(text, title, english):
    text = " ".join(text.replace("\u2011", "-").split())
    text = _OPEN_BRACKET.sub("", text).rstrip(" .。,，;；")
    if title and text.casefold().startswith(title.casefold() + " "):
        text = text[len(title) + 1 :]
    if english:
        return text
    text = re.sub(r"(?<=[^\x00-\x7f])\s*,\s*|,\s*(?=[^\x00-\x7f])", "，", text)
    # Leave out a first clause that says the title again after its verb.
    first, _, rest = text.partition("，")
    return rest if rest and len(first) > 5 and first[2:] in title else text


def _short_title(title):
    """Return a title that is safe between quotes, or "" for a notice."""
    title = clean_publisher_label(title).translate(_TITLE_QUOTES)
    # Two single quotes look like a double one.
    title = re.sub(r"(['‘’])['‘’]+", r"\1", title)
    title = " ".join(
        "".join(
            char if unicodedata.category(char) not in _HIDDEN else " "
            for char in title
        ).split()
    )
    columns = 0
    for end, char in enumerate(title):
        columns += 2 if unicodedata.east_asian_width(char) in "FW" else 1
        if columns > _TITLE_COLUMNS:
            cut = title[:end]
            if char.isascii() and " " in cut:
                cut = cut[: cut.rindex(" ")]
            return _OPEN_BRACKET.sub("", cut).rstrip() + "…"
    return title


def _facts(dataset, request, english):
    """Catalog facts that help to choose: the recorded period, the years in
    file names when the period lacks them, and the first formats."""
    request = unicodedata.normalize("NFKC", request)
    separator = ", " if english else "、"
    facts = []
    start, end = dataset["coverage"]["start"], dataset["coverage"]["end"]
    if coverage_status(start, end) == "invalid":
        start = end = None
    if start or end:
        facts.append(_period(start, end, english))
    if years := _other_file_years(dataset, start, end, request):
        listed = separator.join(years)
        facts.append(
            f"file names say {listed}" if english else f"檔名標示 {listed} 年"
        )
    asked = set(map(canonical_format, re.findall(r"[A-Za-z0-9]+", request)))
    # A label can be any text of the publisher. Only known formats are shown.
    known = dict.fromkeys(
        filter(None, map(canonical_format, dataset["formats"]))
    )
    # The formats that the person named come first.
    formats = sorted(known, key=lambda name: name not in asked)[:MAX_FORMATS]
    return facts + ([separator.join(formats)] if formats else [])


def _other_file_years(dataset, start, end, request):
    """All years in file names, or those that the person asked for if they
    lie outside the recorded period."""
    years = list(map(str, dataset["file_years"]))
    if not (start or end):
        return years
    first, last = start or "0", end or "9"
    asked = _YEAR.findall(request)
    return [y for y in years if y in asked and not first[:4] <= y <= last[:4]]


def _period(start, end, english):
    if not (start and end):
        bound = _moment(_date(start or end), english)
        if english:
            return f"from {bound}" if start else f"until {bound}"
        return f"{bound}起" if start else f"至 {bound}"
    first, last = _date(start), _date(end)
    # Months help for a short period, unless it is one of whole years.
    if (
        (first[1] and last[1])
        and last[0] - first[0] < 2
        and (first[1], last[1]) != (1, 12)
    ):
        return _months(first, last, english)
    years = "–".join(dict.fromkeys((str(first[0]), str(last[0]))))
    return years if english else f"{years} 年"


def _months(first, last, english):
    if first == last:
        return _moment(first, english)
    opening, closing = _moment(first, english), _moment(last, english)
    if english:
        if first[0] == last[0]:
            opening = calendar.month_name[first[1]]
        return f"{opening} to {closing}"
    if first[0] == last[0]:
        closing = f"{last[1]} 月"
    return f"{opening}至 {closing}"


def _date(value):
    year, *rest = (int(part) for part in value.split("-"))
    return year, rest[0] if rest else None


def _moment(date, english):
    year, month = date
    if english:
        return f"{calendar.month_name[month]} {year}" if month else str(year)
    return f"{year} 年 {month} 月" if month else f"{year} 年"

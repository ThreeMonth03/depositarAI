"""Write each summary sentence from catalog facts and the model's words.

The model explains what a dataset holds. The code writes the title, the
period and every other number from the same catalog record, so only the
explanation needs a check: its source, its language and that it has no
number, unlisted format, contact detail or markup.
"""

import calendar
import json
import logging
import re
import unicodedata
from collections import Counter

from search.catalog.formats import canonical_format

from ...retrieval.metadata import coverage_status
from ...shared.stages import current_trace
from ..public_replies import MAX_OVERVIEW_SENTENCE_CHARS
from .publisher_text import clean_publisher_label, has_contact

LOGGER = logging.getLogger("uvicorn.error.overview")

MAX_SENTENCES = 3
MAX_EXPLANATION_CHARS = 200
# About one line of the summary panel. The card shows the whole title.
_TITLE_COLUMNS = 80

# A Latin word, which may have digits as in PM2.5, COVID-19 or SM4BAT-FS.
_WORD = r"(?<![A-Za-z0-9])(?<![A-Za-z0-9][.-])[A-Za-z](?:[.-]?[A-Za-z0-9])*"
# A calendar date in Chinese, a number with its separators and unit as in
# 1,000 or 5km, or a run of Chinese numerals as in 十七世紀.
_NUMBER = re.compile(
    rf"(?P<word>{_WORD})"
    r"|(?P<date>(?:民國\s*\d+|(?<!\d)\d{4})\s*年"
    r"(?:\s*\d+\s*月(?:\s*\d+\s*日)?)?)"
    r"|\d+(?:[.,:/]\d+|-?[A-Za-z0-9]+)*|[〇○零一二三四五六七八九十百千萬兩]{2,}"
)
_YEAR = re.compile(r"(?<!\d)(?:1[5-9]|20)\d\d(?!\d)")
_MARKUP = re.compile(
    r"[<>`|#*@\[\]{}\\?]|\.\.|://|(?<![a-z0-9])[a-z0-9-]{2,}\.[a-z]{2,}",
    re.IGNORECASE | re.ASCII,
)
# Controls, bidirectional overrides, private use and unassigned characters.
_HIDDEN = frozenset({"Cc", "Cf", "Co", "Cs", "Cn"})
_HAN = re.compile(r"[\u3400-\u9fff\U00020000-\U0003ffff]")
_LONG_LATIN_WORD = re.compile(r"[^\W\d_]{4,}")
# Inside a title, marks that look like the quotes around it.
_TITLE_QUOTES = str.maketrans(
    '“”„‟"＂″〝〞〟❝❞〈〉\u2329\u232a⟨⟩❬❭', "‘’‘‘''’‘’’‘’「」「」「」「」"
)


def without_numbers(value):
    """Leave the numbers out of nested model input.

    The model cannot misstate a date, a count or a measured value that it
    never reads. A mark takes the place of all but whole dates.
    """
    if isinstance(value, str):
        return _NUMBER.sub(
            lambda match: match["word"] or ("" if match["date"] else "[?]"),
            _normal(value),
        )
    if isinstance(value, list):
        return [without_numbers(item) for item in value]
    if isinstance(value, dict):
        return {key: without_numbers(item) for key, item in value.items()}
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
    :param request: the person's request, which selects the shown formats.
    :param confirmed_sources: the datasets that meet all applied conditions,
        which come first, or None when there were no conditions.
    :return: at most three ``{"text", "sources"}`` sentences. When the model
        found no match, one sentence that says so and names the closest. When
        no explanation can be shown, one sentence that names the first match.
    """
    checked = []
    used = set()
    for draft in map(_without_gaps, drafts):
        reason = _draft_rejection(draft, datasets, used, english)
        checked.append((draft, reason))
        if reason is None:
            used.add(draft["source"])

    def unconfirmed(source):
        return confirmed_sources is not None and (
            source not in confirmed_sources
        )

    usable = [draft for draft, reason in checked if reason is None]
    usable.sort(
        key=lambda draft: (
            unconfirmed(draft["source"]),
            draft["match"] != "yes",
        )
    )
    matching = [draft for draft in usable if draft["match"] != "no"]
    shown = matching[:MAX_SENTENCES] or usable[:1]
    named = [
        draft["source"]
        for draft, reason in checked
        if reason in ("invalid_text", "wrong_language")
        and draft["match"] != "no"
        and not shown
    ]
    named = sorted(named, key=unconfirmed)[:1]
    _record_verdicts(checked, shown, named)
    parts = [(draft["source"], draft["contains"]) for draft in shown]
    parts += [(source, None) for source in named]
    return [
        {
            "text": sentence(
                datasets[source - 1],
                explanation,
                request,
                english=english,
                matches=bool(matching or named),
            ),
            "sources": [source],
        }
        for source, explanation in parts
    ]


def _without_gaps(draft):
    """End an explanation before the clause that has a left-out number."""
    if type(draft) is dict and type(draft.get("contains")) is str:
        text = re.sub(r"[,，][^,，]*\?.*", "", draft["contains"], flags=re.S)
        return draft | {"contains": text}
    return draft


def _draft_rejection(draft, datasets, used, english):
    if (
        type(draft) is not dict
        or type(draft.get("contains")) is not str
        or draft.get("match") not in ("yes", "partly", "no")
    ):
        return "invalid_sentence"
    source = draft.get("source")
    if (
        type(source) is not int
        or not 1 <= source <= len(datasets)
        or source in used
    ):
        return "invalid_sources"
    record = _normal(json.dumps(datasets[source - 1], ensure_ascii=False))
    return rejection(draft["contains"], record, english=english)


def _verdicts(checked, shown, named):
    """Pair each draft with its verdict, in the order of the reply."""
    yield from ((draft, "kept") for draft in shown)
    yield from (({"source": source}, "metadata_fallback") for source in named)
    for draft, reason in checked:
        if reason is None and any(draft is item for item in shown):
            continue
        limit = "sentence_limit"
        if reason is None and draft["match"] == "no":
            limit = "no_match"
        yield draft, reason or limit


def _record_verdicts(checked, shown, named):
    verdicts = list(_verdicts(checked, shown, named))
    if (trace := current_trace.get()) is not None:
        trace.overview_input(checked)
        for draft, verdict in verdicts:
            source = draft.get("source") if type(draft) is dict else None
            trace.overview_candidate([source], verdict)
    removed = Counter(verdict for _, verdict in verdicts)
    del removed["kept"], removed["metadata_fallback"]
    LOGGER.info(
        "%s",
        json.dumps(
            {
                "event": "overview_validation",
                "input_sentences": len(checked),
                "kept_sentences": len(shown),
                "removed_by_reason": removed,
            },
            separators=(",", ":"),
        ),
    )


def rejection(text, record, *, english):
    """Return why an explanation is not shown, or None.

    :param record: the text of the cited record, whose names may stay in
        their own script.
    """
    checked = _normal(text)
    names = {match["word"] for match in _NUMBER.finditer(record)} - {None}
    # A name with a digit is no number when the record has the same name.
    unnamed = _NUMBER.sub(
        lambda match: "" if match["word"] in names else match["word"] or "0",
        checked,
    )
    if (
        not 1 <= len(text) < MAX_EXPLANATION_CHARS
        or any(unicodedata.category(char) in _HIDDEN for char in checked)
        or any(char.isnumeric() and not _HAN.match(char) for char in unnamed)
        or _MARKUP.search(checked)
        or has_contact(checked)
        or _formats(checked) - _formats(record)
        # A record can dictate a text. The model's own words differ from it.
        or _letters(checked) in _letters(record)
    ):
        return "invalid_text"
    return None if _in_language(checked, record, english) else "wrong_language"


def _formats(text):
    """The file formats a text names, from the catalog's list of formats."""
    words = re.findall(r"[A-Za-z0-9]+", text)
    return {
        canonical_format(word) or canonical_format(word.removesuffix("s"))
        for word in words
    } - {None}


def _letters(text):
    """A text without the spaces, punctuation and case it is written with."""
    return "".join(filter(str.isalnum, text.casefold()))


def _in_language(text, record, english):
    """Whether the prose is in the asked language, apart from names that the
    record has in their own script."""
    foreign = "".join(
        char if char.isalpha() and not _common_letter(char, english) else " "
        for char in text
    ).split()
    if any(name not in record for name in foreign):
        return False
    han = len(_HAN.findall(text))
    latin = len(_LONG_LATIN_WORD.findall(_HAN.sub(" ", text)))
    # An English sentence about a Chinese record can have long names.
    return latin > han / 4 if english else han > latin


def _common_letter(char, english):
    if unicodedata.name(char, "").startswith("LATIN "):
        return True
    if english:
        return False
    # Big5 has the characters of Traditional Chinese and no simplified form.
    try:
        char.encode("big5")
    except UnicodeEncodeError:
        return False
    return bool(_HAN.match(char))


def sentence(dataset, explanation, request, *, english, matches=True):
    """Compose one shown sentence.

    :param explanation: the model's words, or None to name the dataset only.
    :param matches: whether any dataset matches the request.
    """
    title = _short_title(dataset["title"])
    if english:
        name = f"“{title}”" if title else "this dataset"
        lead = f"{name[0].upper()}{name[1:]} "
        if not matches:
            lead = (
                "None of these datasets clearly matches. "
                f"The closest is {name}, which "
            )
        elif explanation is None:
            lead = f"The closest match is {name}"
    else:
        lead = f"〈{title}〉" if title else "這個資料集"
        if not matches:
            lead = f"沒有明確符合的資料集，最接近的是{lead}，"
        elif explanation is None:
            lead = f"最接近的是{lead}"
    text = lead + _explanation(explanation or "", title, english)
    facts = _facts(dataset, request, english)
    # The API limits a sentence. The last facts are the least useful.
    while len(text + _tail(facts, english)) > MAX_OVERVIEW_SENTENCE_CHARS:
        facts.pop()
    return text + _tail(facts, english)


def _tail(facts, english):
    if english:
        return f" ({', '.join(facts)})." if facts else "."
    return f"（{'，'.join(facts)}）。" if facts else "。"


def _explanation(text, title, english):
    text = " ".join(text.replace("\u2011", "-").split())
    text = text.rstrip(" .。,，;；")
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
            # An opening bracket without its end reads like a mistake.
            return re.sub(r"\s*(?<=.)[(（][^)）]*$", "", cut).rstrip() + "…"
    return title


def _facts(dataset, request, english):
    """Catalog facts that help to choose: the recorded period, the years in
    file names when the period lacks them, and formats the person named."""
    request = unicodedata.normalize("NFKC", request)
    facts = []
    start, end = dataset["coverage"]["start"], dataset["coverage"]["end"]
    if coverage_status(start, end) == "invalid":
        start = end = None
    if start or end:
        facts.append(_period(start, end, english))
    if years := _other_file_years(dataset, start, end, request):
        separator = ", " if english else "、"
        listed = separator.join(years)
        facts.append(
            f"file names say {listed}" if english else f"檔名標示 {listed} 年"
        )
    facts.extend(
        label
        for label in dict.fromkeys(dataset["formats"])
        if label
        and re.search(
            rf"(?<![a-z0-9]){re.escape(label)}(?![a-z0-9])",
            request,
            re.IGNORECASE | re.ASCII,
        )
    )
    return facts


def _other_file_years(dataset, start, end, request):
    years = [
        year
        for year in dataset["file_years"]
        if not (start or end)
        or (start and year < int(start[:4]))
        or (end and year > int(end[:4]))
    ]
    if start or end:
        asked = {int(year) for year in _YEAR.findall(request)}
        years = [year for year in years if year in asked]
    return [str(year) for year in years]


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

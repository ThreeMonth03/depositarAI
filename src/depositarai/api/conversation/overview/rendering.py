"""Write a sentence from the checked explanation and catalog facts."""

import calendar
import re
import unicodedata
from collections.abc import Mapping, Sequence
from typing import Any

from depositarai.api.conversation.dates.civil_dates import stated_civil_periods
from depositarai.api.conversation.wire.public_replies import (
    MAX_OVERVIEW_SENTENCE_CHARS,
)
from depositarai.api.retrieval.card_fields import coverage_status
from depositarai.catalog.formats import canonical_format
from depositarai.conditions.predicates import query_years

from .publisher_text import clean_publisher_label
from .record_text import _YEAR, _normal

MAX_FORMATS = 3

# About one line of the summary panel. The card shows the whole title.
_TITLE_COLUMNS = 80

# An opening bracket without its end reads like a mistake.
_OPEN_BRACKET = re.compile(r"(?<=.)[(（][^)）]*$")

# Controls, bidirectional overrides, private use and unassigned characters.
_HIDDEN = frozenset({"Cc", "Cf", "Co", "Cs", "Cn"})

# Inside a title, marks that look like the quotes around it.
_TITLE_QUOTES = str.maketrans(
    '“”„‟"〝〞〟❝❞〈〉⟨⟩❬❭', "‘’‘‘'‘’’‘’「」「」「」"
)

_ENGLISH = {
    "title": "“{}”",
    "untitled": "this dataset",
    "gap": " ",
    "closest": "The closest match is ",
    "which": ", which ",
    "doubt": ", but it doesn’t seem to fit your request exactly.",
    "it": " It ",
    "partly": "This may only partly match your request: ",
    "all_partly": "These may only partly match your request: ",
    "also": "Also related: ",
    "end": ".",
}
_CHINESE = {
    "title": "〈{}〉",
    "untitled": "這個資料集",
    "gap": "",
    "closest": "最接近的是",
    "which": "，",
    "doubt": "，但看起來不完全符合你的需求。",
    "it": "這筆資料",
    "partly": "這筆資料可能只符合部分需求：",
    "all_partly": "以下資料可能只符合部分需求：",
    "also": "另外可參考：",
    "end": "。",
}
# The prompt asks for an explanation that starts with such a verb.
CHINESE_VERBS = ("收錄", "記錄", "有")
# Such a rest needs the clause before it, or the bracket that is still open.
_GOES_ON = re.compile(r"但|並|以及|其中|不過|[^(（]*[)）]")
_LEADS = ("closest", "partly", "all_partly", "also")


def _has_lead(text: str, english: bool):
    """Whether a text has a phrase that only the code writes."""
    words = _ENGLISH if english else _CHINESE
    text = _normal(text).casefold()
    return any(
        _normal(words[lead]).strip().casefold() in text for lead in _LEADS
    )


def sentence(
    dataset: Mapping[str, Any],
    explanation: str | None,
    request: str,
    *,
    english: bool,
    lead: str = "",
    closest: bool = False,
    fits: bool = True,
):
    """Compose one shown sentence.

    :param explanation: the model's words, or None to name the dataset only.
    :param request: what the person wrote. The facts it names come first.
    :param lead: the key of the text that the sentence starts with.
    :param closest: whether to call the dataset the closest match.
    :param fits: False if the closest dataset does not seem to fit. The
        sentence says so about this dataset only, never about the others.
    """
    words = _ENGLISH if english else _CHINESE
    title = _short_title(dataset["title"])
    text = _explanation(explanation or "", title, english)
    start = words["title"].format(title) if title else words["untitled"]
    link, end = words["gap"], words["end"]
    if closest:
        start = words["closest"] + start
        link = words["which"] if fits else words["doubt"] + words["it"]
        end = end if fits or text else words["doubt"]
    start = (words[lead] if lead else "") + start
    start = start[0].upper() + start[1:] + (text and link + text)
    facts = _facts(dataset, request, english)
    # The API limits a sentence. The last facts are the least useful.
    while len(start + _listed(facts, english) + end) > (
        MAX_OVERVIEW_SENTENCE_CHARS
    ):
        facts.pop()
    return start + _listed(facts, english) + end


def _listed(facts: Sequence[str], english: bool):
    if not facts:
        return ""
    return f" ({', '.join(facts)})" if english else f"（{'，'.join(facts)}）"


def _explanation(text: str, title: str, english: bool):
    text = _OPEN_BRACKET.sub("", text).rstrip(" ,，")
    if title and text.casefold().startswith(title.casefold() + " "):
        text = text[len(title) + 1 :]
    if english:
        return text
    text = re.sub(r"(?<=[^\x00-\x7f])\s*,\s*|,\s*(?=[^\x00-\x7f])", "，", text)
    # Leave out a first clause that says only the title again. Any other word
    # in it can change the meaning, as in 不含水質監測資料，只有站名.
    first, _, rest = text.partition("，")
    said = re.sub(f"^(?:{'|'.join(CHINESE_VERBS)})", "", first)
    repeats = len(said) > 3 and said in title
    return rest if rest and repeats and not _GOES_ON.match(rest) else text


def _short_title(title: str):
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


def _facts(dataset: Mapping[str, Any], request: str, english: bool):
    """Catalog facts that help to choose: the recorded period, the years in
    file names when the period lacks them, and the first formats."""
    request = unicodedata.normalize("NFKC", request)
    separator = ", " if english else "、"
    start, end, facts = _recorded_period(dataset["coverage"], english)
    if years := _other_file_years(dataset, start, end, request):
        listed = separator.join(_year_runs(years, english))
        facts.append(
            f"file names say {listed}" if english else f"檔名標示 {listed} 年"
        )
    named = list(map(canonical_format, re.findall(r"[A-Za-z0-9]+", request)))
    # A label can be any text of the publisher. Only known formats are shown.
    known = dict.fromkeys(
        filter(None, map(canonical_format, dataset["formats"]))
    )
    # The formats that the person named come first, in the person's order.
    formats = sorted(known, key=[*named, *known].index)[:MAX_FORMATS]
    return facts + ([separator.join(formats)] if formats else [])


def _year_runs(years: Sequence[str], english: bool):
    """Join more than three years into runs without a gap."""
    if len(years) <= 3:
        return years
    runs: list[list[str]] = []
    for year in years:
        if runs and int(year) == int(runs[-1][-1]) + 1:
            runs[-1].append(year)
        else:
            runs.append([year])
    to = "to" if english else "至"
    return [
        run[0] if len(run) == 1 else f"{run[0]} {to} {run[-1]}" for run in runs
    ]


def _recorded_period(coverage: Mapping[str, Any], english: bool):
    """The period that the card shows, and the words for it."""
    start, end = coverage["start"], coverage["end"]
    if not (start or end) or coverage_status(start, end) == "invalid":
        return None, None, []
    period = _period(start, end, english)
    if coverage.get("source") == "title":
        period = ("title says " if english else "標題標示 ") + period
    return start, end, [period]


def _other_file_years(
    dataset: Mapping[str, Any],
    start: str | None,
    end: str | None,
    request: str,
):
    """All years in file names, or those that the person asked for if they
    lie outside the recorded period."""
    years = list(map(str, dataset["file_years"]))
    if not (start or end):
        return years
    first, last = start or "0", end or "9"
    asked = _YEAR.findall(request)
    # 2019 to 2021 also asks for 2020, and 民國109年 is 2020.
    spans = [query_years(*days) for days in stated_civil_periods(request)]
    return [
        year
        for year in years
        if not first[:4] <= year <= last[:4]
        and (
            year in asked
            or any(low <= int(year) <= high for low, high in spans)
        )
    ]


def _open_period(start: str | None, end: str | None, english: bool):
    bound = _moment(_date(start or end or ""), english)
    if english:
        return f"from {bound}" if start else f"until {bound}"
    return f"{bound}起" if start else f"至 {bound}"


def _period(start: str | None, end: str | None, english: bool):
    if not (start and end):
        return _open_period(start, end, english)
    first, last = _date(start), _date(end)
    # Months help for a short period, unless it is one of whole years.
    if (
        (first[1] and last[1])
        and last[0] - first[0] < 2
        and (first[1], last[1]) != (1, 12)
    ):
        return _months(first, last, english)
    if first != last and first[0] == last[0] and None in first + last:
        ends = _moment(first, english), _moment(last, english)
        return (" to " if english else "至 ").join(ends)
    years = "–".join(dict.fromkeys((str(first[0]), str(last[0]))))
    return years if english else f"{years} 年"


def _months(
    first: tuple[int, int | None], last: tuple[int, int | None], english: bool
):
    if first == last:
        return _moment(first, english)
    opening, closing = _moment(first, english), _moment(last, english)
    if english:
        if first[0] == last[0]:
            opening = calendar.month_name[first[1] or 0]
        return f"{opening} to {closing}"
    if first[0] == last[0]:
        closing = f"{last[1]} 月"
    return f"{opening}至 {closing}"


def _date(value: str):
    year, *rest = (int(part) for part in value.split("-"))
    return year, rest[0] if rest else None


def _moment(date: tuple[int, int | None], english: bool):
    year, month = date
    if english:
        return f"{calendar.month_name[month]} {year}" if month else str(year)
    return f"{year} 年 {month} 月" if month else f"{year} 年"

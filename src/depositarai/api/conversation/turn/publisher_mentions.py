"""Read the publishers that a message names, in both languages."""

import re
from bisect import bisect_left
from collections.abc import Collection, Iterable, Mapping, Sequence

from depositarai.api.conversation.dates.calendar_masking import same_clause
from depositarai.api.conversation.dates.calendar_ranges import (
    _RANGE_EXCLUSION_SUFFIX,
)
from depositarai.catalog.publishers import publisher_key
from depositarai.catalog.search_terms import word_edges

from .file_polarity import separates_values, starts_list
from .mention_parts import Found, choice_refusal, unread
from .wording import is_connecting

_ASKING = re.compile(
    r"(?:[請请]|[幫帮](?:我|忙)|我[想要]*|想|要|[尋寻]?找|[搜查][尋寻詢询]?)*"
)


_PUBLISHING_VERB = r"所?(?:[發发][布佈]|提供|出版)"
_PUBLISHER = re.compile(
    r"(?:(?:由\s*)?(?P<zh>[^\s,;。、的]{1,16}?(?:[局署部處处院所館馆]|中心|政府"
    r"|公司|大[學学]|[協协學学]?[會会])))?"
    rf"(?P<verb>{_PUBLISHING_VERB}(?:\s*或\s*{_PUBLISHING_VERB})*)"
    r"|\b(?:(?:published|released|issued|provided)|(?P<not>not))"
    r"\s+by\s+(?P<en>[^,;.]+?)"
    r"(?=\s+(?:since|from|in|after|before|on|about)\b|[,;.]|$)",
    re.I,
)


def publisher_tail(text: str):
    """A complete label can be followed by a restriction or a refusal."""
    return bool(
        re.fullmatch(r"\s+only\s*", text, re.I)
        or _RANGE_EXCLUSION_SUFFIX.fullmatch(text.strip())
    )


def publisher_start(text: str):
    match = _ASKING.match(text)
    return match.end() if match else 0


def publishers(query: str):
    """Keep the name offsets so a catalog label can extend past a comma."""
    for match in _PUBLISHER.finditer(query):
        yield match.start() + publisher_start(match[0]), match


_PUBLISHED_DATA = re.compile(r"\s*(?:的\s*)?(?:[資资]料集?|[數数][據据])?")


_ALTERNATIVE = re.compile(r"\s*(?:[,，]\s*)?(?:\b(?:or|and)\b|或|、)", re.I)


def listed_publishers(
    source: str,
    text: str,
    origin: Sequence[int],
    names: Mapping[str, tuple[str, ...]],
):
    """Find the longest names of the catalog in the visitor's own words.

    A verified short name can be an ordinary word, so only a title is bare.
    """
    for (start, end), name in _whole_names(source, names):
        span = bisect_left(origin, start), bisect_left(origin, end)
        values = names[name]
        title = bool(values) and name == publisher_key(values[0])
        if text[slice(*span)].strip():
            yield Found(span, "publisher", values, bare=title)


def joined(text: str, names: Iterable[Found]):
    """Make one choice of the names with only list signs between them.

    They are alternatives, because a dataset has one publisher. A comma can
    also end a clause, so it needs a list behind it, as in A, B and C.
    """
    result: list[Found] = []
    for item in reversed([*names]):
        last = result[-1] if result else item
        between = text[item.span[1] : last.span[0]]
        if (
            item.values
            and last.values
            and separates_values(between)
            and (between.strip() != "," or len(last.values) > 1)
        ):
            item = result.pop()._replace(
                span=(item.span[0], last.span[1]),
                values=tuple(dict.fromkeys(item.values + last.values)),
                bare=item.bare or last.bare,
            )
        result.append(item)
    return result[::-1]


def _whole_names(text: str, names: Collection[str]):
    key = publisher_key(text)
    # Lowercasing İ adds a character. Keep offsets in the visitor's text.
    offsets = [i for i, char in enumerate(text) for _ in char.lower()]
    lengths = sorted(set(map(len, names)), reverse=True)
    stop = 0
    for start in range(len(key)):
        if start < stop:
            continue
        for length in lengths:
            name = key[start : start + length]
            if name in names and re.compile(
                word_edges(name, re.escape(name))
            ).match(key, start):
                stop = start + len(name)
                yield (offsets[start], offsets[stop - 1] + 1), name
                break


def standing(text: str, names: Iterable[Found], conditions: Sequence[Found]):
    """Choose the names that no other condition explains.

    臺中 cuts through 中文 in 臺中文化, and a place and a year cover each word
    of a publisher called Taipei 2022. The same name gets one number, and
    another one if the message also refuses it.
    """
    read = {(item.field, item.values, False) for item in conditions}
    for item in names:
        start, end = item.span
        beside = [
            other.span
            for other in conditions
            if other.span[0] < end and start < other.span[1]
        ]
        own = set(range(start, end)).difference(*(range(*s) for s in beside))
        refused = choice_refusal(text[:start], text[end:]) == "undecided"
        reading = item.field, item.values, refused
        if (
            reading not in read
            and all(start <= a and b <= end for a, b in beside)
            and any(text[at].isalnum() for at in own)
        ):
            # A short name doesn't stand for the title that follows it.
            if item.bare:
                read.add(reading)
            yield item


def read_publishers(
    text: str, conditions: Sequence[Found], names: Sequence[Found]
):
    """Read each phrase that says who published the data."""
    names, found = joined(text, names), []
    for start, match in publishers(text):
        if match["en"]:
            item = _english_publisher(text, start, match, conditions, names)
        else:
            item = _chinese_publisher(text, start, match, conditions, names)
        if item:
            found.append(item)
    return unread(_publisher_lists(text, found), [])


def _publisher_lists(text: str, items: Sequence[Found]):
    # A second Chinese verb can share the first one's clause. Look for
    # the connector after the first verb, even inside the second span.
    result: list[Found] = []
    for item in items:
        if result:
            previous = result[-1]
            tail = text[previous.span[1] :]
            # A second phrase can start before the first verb when its
            # subject and connector are part of the same Chinese clause.
            overlap = item.span[0] < previous.span[1]
            linked = _ALTERNATIVE.match(tail, _data_end(tail, 0))
            if linked or (
                overlap
                and _ALTERNATIVE.search(
                    tail, 0, item.span[1] - previous.span[1]
                )
            ):
                result[-1] = Found(
                    (previous.span[0], _data_end(text, item.span[1])), "other"
                )
                continue
        result.append(item)
    return result


def _data_end(text: str, end: int):
    data = _PUBLISHED_DATA.match(text, end)
    return end + len(data[0].rstrip()) if data else end


def _chinese_publisher(
    text: str,
    start: int,
    match: re.Match[str],
    conditions: Sequence[Found],
    names: Sequence[Found],
):
    end = match.start("verb")
    stop = len(text[:end].rstrip())
    item = next((m for m in names if m.values and m.span[1] == stop), None)
    first = item.span[0] if item else end
    clause, _ = same_clause(text[:first], "")
    phrase = clause[publisher_start(clause) :].lstrip()
    begin = first - len(phrase)
    # An enumeration comma joins names, even though it ends a date clause.
    if text[:begin].rstrip().endswith("、"):
        prior, _ = same_clause(text[: begin - 1], "")
        begin -= len(prior) + 1 - publisher_start(prior)
        return Found((begin, _data_end(text, match.end())), "other")
    # 水利署發布，CSV starts another condition; 水利署發布、環境部 a list.
    # If the reader knows what follows, it gets a number of its own.
    if starts_list(text[match.end() :].lstrip(" ,，")) and not any(
        separates_values(text[match.end() : known.span[0]])
        for known in (*names, *conditions)
    ):
        return Found((begin, match.end()), "other")
    lead = _chinese_lead(phrase, begin, conditions) if item else None
    if item and lead is not None:
        return item._replace(
            span=(first - len(lead), match.end()),
            cue=choice_refusal(lead.rstrip().removesuffix("由"), ""),
            bare=False,
        )
    if _ALTERNATIVE.search(text, begin, end):
        return Found((begin, _data_end(text, match.end())), "other")
    if explicit := re.search(r"(?:^|\s)(由\s*\S+)\s*$", text[begin:end]):
        return Found((begin + explicit.start(1), match.end()), "other")
    notice = Found((max(start, begin), match.end()), "other")
    return notice if match["zh"] and unread([notice], conditions) else None


def _chinese_lead(phrase: str, begin: int, conditions: Sequence[Found]):
    """Find the words before a name that belong to it, as in 潮位 由海星研究所.

    A space can separate a place or a format from the publisher. The last word
    of CC BY is no "by" before the name.
    """
    for gap in (0, *(match.end() for match in re.finditer(r"\s+", phrase))):
        if re.search(r"(?:或|\bor)\s+$", phrase[:gap], re.I):
            return None
        if _publisher_lead(phrase[gap:].rstrip().removesuffix("由")):
            ends = [
                item.span[1] - begin
                for item in conditions
                if item.span[0] < begin + gap < item.span[1]
            ]
            return phrase[max([gap, *ends]) :].lstrip()
    return None


def _english_publisher(
    text: str,
    start: int,
    match: re.Match[str],
    conditions: Sequence[Found],
    names: Sequence[Found],
):
    begin = match.start("en")
    end = match.end()
    for item in conditions:
        if (
            item.field in {"formats", "extensions"}
            and begin < item.span[0] < end
        ):
            end = item.span[0]
    name = text[begin:end].rstrip("?!？！ ")
    if end < match.end():
        name = re.sub(r"\s+(?:and|or)$", "", name, flags=re.I)
    limit = begin + len(name)
    item = next(
        (
            m
            for m in names
            if begin <= m.span[0] <= limit
            and _publisher_lead(text[begin : m.span[0]])
        ),
        None,
    )
    stop = item.span[1] if item else limit
    if link := _another(text, stop, conditions, names):
        end = _list_end(text, link, limit, conditions)
        return Found((start, end), "other")
    if (
        item
        and item.values
        and (stop >= limit or publisher_tail(text[stop:limit]))
    ):
        cue = "undecided" if match["not"] else ""
        return item._replace(span=(start, stop), cue=cue, bare=False)
    if match["not"] and not re.search(r"\bor\b", name, re.I):
        return None
    return Found((start, limit), "other")


def _another(
    text: str, stop: int, conditions: Sequence[Found], names: Sequence[Found]
):
    """Find what joins a second publisher. "And CSV only" names none.

    With a second publisher in the message, any "and" can join one.
    """
    link = _ALTERNATIVE.match(text, stop)
    several = sum(len(item.values) for item in names) > 1
    if not link or several or not re.search(r"\band\b", link[0], re.I):
        return link
    only_format = any(
        item.field in {"formats", "extensions"}
        and not text[link.end() : item.span[0]].strip()
        and re.match(r"\s+only\b", text[item.span[1] :], re.I)
        for item in conditions
        if item.span[0] >= link.end()
    )
    return None if only_format else link


def _list_end(
    text: str, link: re.Match[str], limit: int, conditions: Sequence[Found]
):
    """End a list of publishers with its clause or before another condition.

    "and not PDF" is a condition of its own, but "and PDF" is in the list.
    """
    if link.start() < limit:
        return limit
    _, rest = same_clause("", text[link.end() :])
    ends = [
        item.span[0]
        for item in conditions
        if item.span[0] > link.end()
        and not separates_values(text[link.start() : item.span[0]])
    ]
    return len(text[: min([link.end() + len(rest), *ends])].rstrip())


def _publisher_lead(prefix: str):
    """Allow connecting words before the name, but never a partial word."""
    return (
        not re.search(r"[a-z0-9_]$", prefix)
        and is_connecting(prefix)
        and not separates_values(prefix)
    )

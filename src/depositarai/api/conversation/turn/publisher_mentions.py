"""Read the publishers that a message names, in both languages."""

import re
from collections.abc import Mapping, Sequence

from depositarai.api.conversation.dates.calendar_masking import same_clause
from depositarai.api.conversation.dates.calendar_ranges import (
    _RANGE_EXCLUSION_SUFFIX,
)
from depositarai.catalog.publishers import publisher_key

from .file_polarity import separates_values, starts_list
from .mention_parts import Found, choice_refusal, unread
from .wording import (
    is_connecting,
    refusal,
)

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


def read_publishers(
    text: str,
    conditions: Sequence[Found],
    publisher_names: Mapping[str, tuple[str, ...]],
):
    found = []
    for start, match in publishers(text):
        if match["en"]:
            item = _english_publisher(
                text, start, match, conditions, publisher_names
            )
        else:
            item = _chinese_publisher(
                text, start, match, conditions, publisher_names
            )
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
    names: Mapping[str, tuple[str, ...]],
):
    end = match.start("verb")
    clause, _ = same_clause(text[:end], "")
    lead = publisher_start(clause)
    phrase = clause[lead:].lstrip()
    begin = end - len(phrase)
    # An enumeration comma joins names, even though it ends a date clause.
    if text[:begin].rstrip().endswith("、"):
        prior, _ = same_clause(text[: begin - 1], "")
        begin -= len(prior) + 1 - publisher_start(prior)
        return Found((begin, _data_end(text, match.end())), "other")
    # 水利署發布，CSV starts another condition; 水利署發布、環境部 a list.
    if starts_list(text[match.end() :].lstrip(" ,，")):
        return Found((begin, match.end()), "other")
    item = _chinese_name(phrase, begin, match.end(), names) if names else None
    if item:
        return item
    if "或" in phrase and (match["zh"] or names):
        return Found((begin, _data_end(text, match.end())), "other")
    if explicit := re.search(r"(?:^|\s)(由\s*\S+)\s*$", phrase):
        return Found((begin + explicit.start(1), match.end()), "other")
    if match["zh"]:
        notice = Found((max(start, begin), match.end()), "other")
        if unread([notice], conditions):
            return notice
    return None


def _chinese_name(
    phrase: str, begin: int, end: int, names: Mapping[str, tuple[str, ...]]
):
    known = _known_names(phrase, names)
    if not known:
        return None
    # Try the full label first. A space can separate a place or a
    # format from the publisher, but can also occur inside its name.
    for offset in (0, *(space.end() for space in re.finditer(r"\s+", phrase))):
        prefix = phrase[:offset].rstrip()
        if re.search(r"(?:或|、|\bor)\s*由?$", prefix, re.I):
            break
        part = phrase[offset:].rstrip()
        if not part:
            break
        if prefix.endswith("由"):
            continue
        part = re.sub(r"^由\s+", "由", part)
        candidate = Found((begin + offset, end), "other")
        resolved = _publisher(part, candidate, known)
        if resolved.values:
            if offset and refusal(prefix, ""):
                return resolved._replace(cue="undecided")
            return resolved
    return None


def _english_publisher(
    text: str,
    start: int,
    match: re.Match[str],
    conditions: Sequence[Found],
    labels: Mapping[str, tuple[str, ...]],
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
    label = _longest_label(text, begin, limit, labels)
    stop = label[0] if label else limit
    if link := _ALTERNATIVE.match(text, stop):
        _, rest = same_clause("", text[link.end() :])
        return Found((start, link.end() + len(rest.rstrip())), "other")
    if match["not"]:
        return (
            Found((start, limit), "other")
            if re.search(r"\bor\b", name, re.I)
            else None
        )
    if label:
        _, values = label
        item = Found((start, stop), "other")
        if len(values) == 1:
            return item._replace(field="publisher", values=values)
        return item
    known = _known_names(name, labels)
    return _publisher(name, Found((start, limit), "other"), known)


def _longest_label(
    text: str, begin: int, limit: int, labels: Mapping[str, tuple[str, ...]]
):
    # A comma or a trailing cue can belong to a longer catalog label.
    # Try whole labels from the same start, longest first.
    for stop in range(len(text), begin, -1):
        if stop < len(text) and text[stop] not in " ,;.!?":
            continue
        if stop < limit and not publisher_tail(text[stop:limit]):
            continue
        if (values := labels.get(publisher_key(text[begin:stop]))) is not None:
            return stop, values
    return None


def _known_names(phrase: str, names: Mapping[str, tuple[str, ...]]):
    """Find the catalog names at the end of the phrase, the longest first."""
    name = publisher_key(phrase.rstrip())
    ends = (name[start:] for start in range(len(name)))
    return {end: names[end] for end in ends if end in names}


def _publisher(phrase: str, item: Found, known: Mapping[str, tuple[str, ...]]):
    """Keep the notice unless a whole name identifies one catalog value."""
    name = publisher_key(phrase.rstrip())
    for end, values in known.items():
        if name.endswith(end):
            prefix = name.removesuffix(end).removesuffix("由")
            if len(values) != 1 or not _publisher_lead(prefix):
                return item
            # 不要臺南市政府發布 includes the refusal in the notice span.
            return item._replace(
                field="publisher",
                values=values,
                cue=choice_refusal(prefix, ""),
            )
    return item


def _publisher_lead(prefix: str):
    """Allow connecting words before the name, but never a partial word."""
    return (
        not re.search(r"[a-z0-9_]$", prefix)
        and is_connecting(prefix)
        and not separates_values(prefix)
    )

"""Find the words of a search topic beside the conditions."""

import re
from collections.abc import Collection, Mapping, Sequence
from itertools import pairwise

from depositarai.api.conversation import cues
from depositarai.api.conversation.dates.calendar_masking import (
    DATE_CLAUSE,
    QUOTED_TITLE,
    without_quantities,
)
from depositarai.api.conversation.dates.calendar_ranges import open_bound_parts
from depositarai.api.conversation.format_wording import (
    _FORMAT_DESCRIPTION,
    _FORMAT_SCOPE,
    FORMAT_LABEL,
)
from depositarai.api.conversation.places.coordinates import NEAR
from depositarai.api.conversation.places.matching import (
    Anchor,
    _nearest_as_nearby,
)
from depositarai.api.conversation.places.names import names_feature
from depositarai.catalog.query import HAN
from depositarai.catalog.search_terms import subject_terms
from depositarai.query_text import checked_query

from .condition_names import _LIMIT
from .file_polarity import may_refuse
from .mention_parts import Mention, numbered
from .wording import A_NOT_A, is_connecting, without_edits


def only_conditions(query: str, mentions: tuple[Mention, ...]) -> bool:
    """Whether the message has nothing but conditions, as in 那 2016 年呢.

    Such a message changes the search in force and never names a subject.
    """
    if not mentions:
        return False
    words = own_words(query, mentions)
    if not words:
        return True
    # In "remove the CSV filter", the filter is the one being removed.
    return all(item.cue == "remove" for item in mentions) and bool(
        re.fullmatch(_LIMIT, without_edits(words), re.I)
    )


# In quotation marks, they are a title.
_THANKS = re.compile(
    rf"{QUOTED_TITLE.pattern}|(?:[謝谢]{{2}}|[感多][謝谢])[你您]?"
)


def may_name_subject(query: str, mentions: Sequence[Mention]) -> bool:
    """Whether words are left beside the conditions.

    Amounts don't count, as in 至少 6200 筆, nor do thanks and words that only
    change a condition, as in 2015 年移除就好.
    """
    words = without_quantities(own_words(query, mentions))
    words = _THANKS.sub(lambda match: match[1] or " ", words)
    return bool(without_edits(words))


def words_left(query: str, subject: str, mentions: Sequence[Mention]):
    """Return the message without its conditions and the subject."""
    words = cues.literal_text(own_words(query, mentions))
    subject = cues.literal_text(subject)
    if subject:
        # Han words can touch their neighbours, as in 2012 年的水鳥.
        start = "" if HAN.fullmatch(subject[0]) else r"(?<!\w)"
        end = "" if HAN.fullmatch(subject[-1]) else r"(?!\w)"
        pattern = start + re.escape(subject) + end
        words = re.sub(pattern, "", words, flags=re.IGNORECASE).strip()
    return words


def says_more(query: str, subject: str, mentions: Sequence[Mention]) -> bool:
    """Whether the message has words beside its conditions and the subject.

    The planner can overlook 沙丘 in 改找沙丘，年份照舊.
    """
    return not is_connecting(words_left(query, subject, mentions))


# In these words, the sign of a refusal is no refusal: 至少, 最少, 多少, 排水,
# 大排, 探討, 檢討, 研討, 討論, 戶外, 野外, 聯外, 外來, 外環. They are the
# most frequent ones in the catalog. Don't add others: a sign in any other
# word only leaves out the words beside the topic.
_WITHIN_WORDS = re.compile(
    r"(?<=[至最多])少"
    r"|排(?=水(?![庫库]))|(?<=大)排(?![開开在到])"
    r"|(?<=[探檢检研])[討讨]|[討讨](?=[論论])"
    r"|(?<=[戶户野聯联])外|外(?=[來来](?!自)|[環环](?![境評评保繞绕]))"
)


def refuses(text: str):
    """Whether any word could refuse something. 有沒有 only asks."""
    return may_refuse(_WITHIN_WORDS.sub(" ", A_NOT_A.sub(" ", text)))


def leaves_out(topic: str, words: str):
    """Whether the topic lost a word such as 吊橋 of 吊橋的檢查表."""
    return bool(subject_terms(without_edits(words)) - subject_terms(topic))


def words_beside(
    query: str, conditions: Sequence[Mention], *, keep: Collection[str] = ()
) -> list[str]:
    """Keep numbered phrases in place, even when a later one repeats them."""
    if conditions and conditions[0].source and query != conditions[0].source:
        query = checked_query(query)
    parts, start, cursor = [], 0, 0
    for key, mention in numbered(conditions).items():
        at = (
            mention.span[0]
            if mention.source == query
            else query.find(mention.text, cursor)
        )
        if at < 0:
            continue
        cursor = at + len(mention.text)
        if key not in keep:
            before = query[start:at]
            if mention.field == "formats":
                before = FORMAT_LABEL.sub("", before)
            elif mention.field == "time":
                before = _without_period_lead(before, query[cursor:])
            parts.append(before)
            start = cursor
    return [*parts, query[start:]]


def own_words(
    query: str, conditions: Sequence[Mention], *, keep: Collection[str] = ()
) -> str:
    """Return the message without these conditions and what connects them."""
    parts = words_beside(query, conditions, keep=keep)
    # Without PDF, the clause 只要 of 改找沙丘，只要 PDF says nothing.
    clauses = [re.split(r"(?<=[,，;；])", part) for part in parts]
    kept = ("".join(c for c in p if not is_connecting(c)) for p in clauses)
    return " ".join(part.strip(" ,，;；.。") for part in kept if part)


# The words around a subject that answers the last search: "I meant otters",
# 那水獺呢 or 改找水獺. "And Quiet Flows the Don" has no question mark, so it
# is a title, and 那瑪夏區呢 names a place.
_LINKED_SUBJECT = re.compile(
    r"(?:(?:no|sorry|不[是對对]|打[錯错]了)\s*[,，]\s*)?"
    r"(?:i\s+meant?\s|(?:it\s+)?should\s+be\s|我[說说指]的是|[應应][該该]是)"
    r"\s*(?P<meant>.*?)"
    r"(?:才[對对])?(?:\s*[,，]\s*(?:not\s|而?不是).+)?"
    r"|(?:no|sorry|不[是對对]|打[錯错]了)\s*[,，]\s*(?P<corrected>.+)"
    r"|(?:and\s+)?(?:(?:search|look)\s+for\s+|find\s+)?"
    r"(?P<instead>.+?)\s+instead\s*[?？]*"
    r"|(?:改[找查看成]|[換换]成|switch\s+to\s)\s*(?P<switched>.+)"
    r"|(?:what|how)\s+about\s+(?P<about>.+?)\s*[?？]*"
    r"|(?:and|also)\s+(?P<also>.+?)\s*[?？]"
    r"|(?P<too>.+?),?\s+(?-i:too)\s*[?？]*"
    r"|(?:那(?!瑪夏|玛夏|[些個个座種种時时邊边裡里])[麼么]?)?(?P<then>.+?)呢\s*[?？]*",
    re.I,
)


def linked_subject(text: str | None):
    """Return the subject of a correction or of a link to the last search."""
    match = _LINKED_SUBJECT.fullmatch(text) if text else None
    if match and match["meant"]:
        return switched_words(match["meant"]) or match["meant"]
    return match[match.lastgroup] if match and match.lastgroup else text


def corrected_words(query: str):
    """Return what "I meant" or 應該是 puts in place of the last subject."""
    match = _LINKED_SUBJECT.fullmatch(query)
    return match["meant"] if match else None


def switched_words(corrected: str):
    """Return what a later clause asks for: 應該是水下噪音，改找海龜."""
    for clause in DATE_CLAUSE.split(corrected)[1:]:
        match = _LINKED_SUBJECT.fullmatch(clause.strip())
        if match and match.lastgroup in {"instead", "switched"}:
            return match[match.lastgroup]
    return None


_PREPOSITION = re.compile(r"\b(?:around|as|at|for|from|in|of)\s+$", re.I)
# Leads to a period: "in the" past year, "at the end of" 2019.
_TO_PERIOD = re.compile(
    r"\b(?:(?:after|at|before|by|during|for|from|in|over|since|until|within)\s+)?"
    r"(?:(?:the\s+)?(?:start|beginning|end)\s+of\s+)?(?:the\s+(?:year\s+)?)?$",
    re.I,
)
# The words that exclude a place leave the topic with it.
_EXCEPT = re.compile(
    r"(?:除了|排除|不是|不要|不含|\b(?:except(?:\s+for)?|excluding|outside"
    r"(?:\s+of)?|other\s+than|not\s+in))\s*$",
    re.I,
)
_OUTSIDE = re.compile(r"^\s*[以之]外(?:的)?")
# In "bridges, CSV only" the word belongs to the format, not to a name.
_ONLY = re.compile(r"^\s+only(?=\s*(?:please\s*)?(?:[,;.!?]|$))", re.I)
# The topic keeps the phrase, even when its role is not applied.
NAMED_ROLES = {"topic", "unsure"}


def without_nearby(topic: str, anchors: Sequence[Anchor]):
    """Keep the lake in 南投縣日月潭附近, without the words around it."""
    for item in anchors:
        if item.parent:
            topic = without_name(topic, item.parent)
        name = re.escape(item.feature)
        before = rf"\b(?:in|near|around)\s+(?={name})"
        topic = re.sub(before, "", topic, flags=re.I)
        topic = re.sub(rf"({name})\s*(?:(?:{NEAR})的?|的)", r"\1 ", topic)
    return " ".join(topic.split())


def without_conditions(
    topic: str,
    conditions: Sequence[Mention],
    named: Sequence[str],
    subject: str,
):
    """Drop the numbered conditions that the planner copied into the topic."""
    original = topic
    topic, boundary = _nearest_as_nearby(topic)
    shift = len(topic) - len(original)
    # Work from the right so that removing a condition leaves earlier
    # offsets intact. A planner's own topic has no question offsets.
    for mention in reversed(conditions):
        if mention.source != original:
            continue
        at = mention.span[0]
        if at >= boundary:
            at += shift
        for match in copied_in(mention, topic, named, subject, at=at):
            before, after = _around(topic, match, mention.field)
            if mention.cue == "exclude":
                # "Near" has left already in "not near Taipei".
                before = re.sub(r"\bnot\s*$", "", before, flags=re.I)
            topic = f"{before} {after}"
    # A repeated condition has the same copies, so one of each is enough.
    others = {
        copy_key(mention): mention
        for mention in reversed(conditions)
        if mention.source != original
    }
    # Match again each time, because nearby words go with a condition.
    while copied := _last_copy(topic, others.values(), named, subject):
        before, after = _around(topic, *copied)
        topic = f"{before} {after}"
    return trimmed(topic)


# 和 joins two conditions or belongs to a word, as in 和牛 and 飽和. Only the
# space that a removed condition leaves on its other side tells them apart.
_LEFT_OVER = re.compile(
    r"^(?:[\s的、,]|[和與与及](?![^\s的、,]))+"
    r"|(?:[\s的、,]|(?<![^\s的、,])[和與与及])+$"
)


def trimmed(topic: str):
    """Drop the connecting words that removed conditions leave behind."""
    topic = _LEFT_OVER.sub("", " ".join(topic.split()))
    # A full stop or empty brackets alone are no topic.
    return topic if re.search(r"\w", topic) else ""


def copy_key(mention: Mention):
    return mention.text, mention.field, mention.cue, mention.signed


def _last_copy(
    topic: str,
    conditions: Collection[Mention],
    named: Sequence[str],
    subject: str,
):
    for mention in conditions:
        # The CC BY in CC BY-NC is no copy of the condition CC BY.
        size = len(mention.text)
        longer = [item.text for item in conditions if len(item.text) > size]
        kept = [*named, *longer]
        if copy := next(copied_in(mention, topic, kept, subject), None):
            return copy, mention.field
    return None


def without_signed_lists(
    topic: str, slots: Mapping[str, Mention], roles: Mapping[str, str]
):
    """A connector between two filters belongs to neither subject."""
    original = topic
    conditions = [
        item
        for key, item in slots.items()
        if roles.get(key, "unsure") not in NAMED_ROLES
    ]
    for first, last in reversed(list(pairwise(conditions))):
        if first.run != last.run or first.source != original:
            continue
        start, end = first.span[1], last.span[0]
        if (
            first.signed
            or last.signed
            or FORMAT_LABEL.search(original[: first.span[0]])
        ):
            topic = topic[:start] + " " * (end - start) + topic[end:]
    return topic


def without_place_name(topic: str, name: str):
    """Remove just the chosen phrase, leaving other names in the subject."""
    return trimmed(without_name(topic, name))


def without_name(topic: str, name: str):
    # The words before a copy can leave with it, so look for the rest again.
    kept = 0
    while (copies := [*_occurrences(name, topic)])[kept:]:
        match = copies[-1 - kept]
        before, after = _around(topic, match, "place")
        if names_feature(topic, match.span()) or re.match(r"\w(?!\w)", after):
            kept += 1
        else:
            topic = f"{before} {after}"
    return topic


def copied_in(
    mention: Mention,
    topic: str,
    named: Sequence[str],
    subject: str = "",
    *,
    inside: bool = False,
    at: int | None = None,
):
    """Find the phrase outside titles and named phrases, or inside a name.

    The last copy comes first, so a caller that needs only it stops there.

    The place in 台中港 belongs to the topic even when it is also a condition,
    but 台中公廁 after a search for 公廁 only names the place.
    """
    kept = [match.span() for match in QUOTED_TITLE.finditer(topic)]
    for phrase in named:
        kept += [match.span() for match in _occurrences(phrase, topic)]
    joined = (r"\s?" if mention.text.isascii() else "") + r"(?!的)\w"
    for match in reversed([*_occurrences(mention.text, topic)]):
        if at not in {None, match.start()} or any(
            a <= match.start() and match.end() <= b for a, b in kept
        ):
            continue
        after = topic[match.end() :]
        name = (
            mention.field != "time"
            and not mention.signed
            and mention.cue not in {"any", "keep", "latest", "exclude"}
            and after.strip() != subject
            and re.match(joined, after)
            and _behind(after, mention.field) == after
        )
        if bool(name) == inside:
            yield match


def _without_period_lead(before: str, after: str):
    """Keep the article in "maps of the 2019 flood" with the flood."""
    if is_connecting(next(iter(after.split()), "")):
        return _TO_PERIOD.sub("", before)
    return before


def _around(topic: str, match: re.Match[str], field: str):
    """Return the topic on both sides of a condition and its bound words."""
    before, after = topic[: match.start()], topic[match.end() :]
    if field == "time":
        prefix, suffix = open_bound_parts(before, after)
        before = before[: prefix.start()] if prefix else before
        after = after[suffix.end() :] if suffix else after
        after = _ONLY.sub("", after.removeprefix("的"))
        before = _without_period_lead(before, after)
    elif field == "place":
        located = cues.without_distance(before + match[0])
        before = _EXCEPT.sub("", located.removesuffix(match[0]))
        before = re.sub(r"\b(?:near|around)\s*$", "", before, flags=re.I)
        after = _behind(after, field)
    else:
        if field == "formats":
            before = FORMAT_LABEL.sub("", before)
        after = _behind(after, field)
    return _PREPOSITION.sub("", before), after


def _behind(after: str, field: str):
    """Drop the words behind a place or a file type that belong to it."""
    if field == "place":
        return _ONLY.sub("", _OUTSIDE.sub("", cues.without_distance(after)))
    noun = rf"\s*{_FORMAT_SCOPE}|{_FORMAT_DESCRIPTION}"
    return _ONLY.sub("", re.sub(noun, "", after, count=1, flags=re.I))


def named_in(text: str, topic: str):
    return any(True for _ in _occurrences(text, topic))


def times_named(text: str, topic: str):
    return sum(1 for _ in _occurrences(text, topic))


def _occurrences(text: str, topic: str):
    """Find the text as whole words; Han text has no word boundaries."""
    before = r"(?<![a-z0-9])" if text[:1].isascii() else ""
    after = r"(?![a-z0-9])" if text[-1:].isascii() else ""
    text = re.sub("[臺台]", "[臺台]", re.escape(text))
    return re.finditer(before + text + after, topic, re.I)

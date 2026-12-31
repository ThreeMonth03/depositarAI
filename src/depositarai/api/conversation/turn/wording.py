"""Read how the words around a condition connect, change or refuse it."""

import re
from collections.abc import Sequence
from typing import Literal, NamedTuple

from depositarai.api.conversation import cues
from depositarai.api.conversation.dates.calendar_cache import _memoize_for_turn
from depositarai.api.conversation.dates.calendar_masking import (
    CONTRAST,
    DATE_CLAUSE,
    same_clause,
    with_breaks,
)
from depositarai.api.conversation.dates.calendar_ranges import (
    _RANGE_EXCLUSION_PREFIX,
    _RANGE_EXCLUSION_SUFFIX,
)
from depositarai.api.conversation.format_wording import _KEEP_FILE_GROUP

from .file_words import REPLACEMENT

_CANCEL = r"取消|清除|移除|解除|去掉|拿掉"


_LINK = (
    r"(?:\s++|[的了也請请和跟與与及、]|什[麼么]|各[種种]|所有|全部|"
    r"\b(?:all|every|an?|the|and|or|please|on|about|by|is|are|fine|ok|okay|will"
    r"|do|works?)\b)"
)


_REST = r"(?:其[他它餘余]|\b(?:else|other|rest)\b)"
_RETAIN = (
    r"(?:沿用|照[舊旧]|保留|維持|维持|不[變变]|原[樣样]|照之前"
    r"|(?:之前|先前|上次|前次|原[本先])[^,。;]{0,30}(?:一[樣样]|相同|一致))"
)
_KEEP = (
    rf"(?:{_RETAIN}|{_KEEP_FILE_GROUP}"
    r"|一[樣样]|相同|同一[個个]?)"
)


# 不可以取消 keeps the limit, and 可不可以取消 asks to lift it.
_MODAL = "[想要能可以應应該该必需用會会有是再把將将]"
_NEGATED = re.compile(
    rf"(?P<asked>{_MODAL})[不沒没](?P=asked){_MODAL}*\s*$"
    rf"|(?P<not>[不別别勿未沒没]{_MODAL}{{0,3}}|\b(?:not|never|without)"
    r"(?:\s+be)?|n['’]t)\s*$",
    re.I,
)


# Words that ask for a condition and name no subject. A message that has only
# these beside its numbered conditions changes the search in force.
_CONNECTING = re.compile(
    r"(?:(?P<back>那[麼么]?|呢|也|\b(?:and|also|too|(?:what|how)\s+about)\b)"
    r"|(?P<instead>\binstead\b)"
    r"|[\s\W]|[嗎吗]|吧|[啊喔哦]|了|的|都|只|就(?:好|可以|行)?"
    r"|即可|可以|而?且|不過|不过|但是?|如果|[還还]是|或者?|以及|[和與与及跟並并]"
    r"|再|先|[另此]外|[請请][問问]|[請请麻]煩?|[幫帮]我|給我|给我|我(?=[想要])|想?要|想|需要"
    r"|[有是](?:沒有|没有|什[麼么]|哪些)?|[會会]|能|[找查看](?:一下|看)?"
    r"|搜[尋寻索]|查[詢询找]|[顯显]示|[列調调]出|[瀏浏][覽览]"
    r"|[改換换變变](?:成|[為为]|用|找|查|看|到)?|加[上入]?|限[定於于制]*|[設设]定?"
    r"|[縮缩](?:小|短)?|[擴扩]大|放[寬宽]|到|在|[從从]|自|於|于|把|用|以"
    r"|[這这那]?(?:之)?(?:前|[後后]|[內内]|[間间]|外|[來来]|起|止|中|[裡里])"
    r"|除了?|排除|略過|略过|[優优]先|不(?:要|用|需要|含|包括|包含)?|去掉|拿掉|取消"
    r"|截至|截止|[為为]止|期[間间]|[時时][間间]|日期|年份|年度|[範范][圍围]"
    r"|[條条]件|格式|[檔档]案?|(?:[副附]|延伸|[擴扩]展)[檔档]?名|[類类]型|[語语]言|版本?|地[區区點点方]"
    r"|附近|[週周][邊边圍围]|[資资]料[集庫库]?|[數数][據据]|[結结]果|部分"
    r"|\b(?:what|how|about|or|but|then|now|as|well|again"
    r"|only|just|please|thanks?|ok(?:ay)?|the|an?|any|some|all|those|these|that"
    r"|this|ones?|it|them|i|i'm|we|me|my|you|your|can|could|would|do|does|have"
    r"|is|are|be|there|should|must|want|need|like|prefer|get|give|show|find|see"
    r"|search|look(?:ing)?|list|use|using|try|make|change|switch|set|limit(?:ed)?"
    r"|restrict(?:ed)?|narrow|widen|extend|move|add|include|including|keep"
    r"|exclude|excluding|skip|omit|except|without|no(?: longer(?= only\b))?"
    r"|not|remove|drop|don't|from|to|for|of"
    r"|in|on|at|by|with|within|inside|since|after|before|until|till|up|during"
    r"|between|through|near|around|close|onwards?|later|earlier|newer|older"
    r"|data(?:sets?)?|files?|formats?|suffix(?:es)?|extensions?|types?|versions?|results?|records?"
    r"|years?|dates?|periods?|times?|range|place|area|region|location"
    r"|availab(?:le|ility)|published|cover(?:s|ing|age)?|dated|browse)\b)",
    re.I,
)


_ONLY_CONNECTING = re.compile(rf"(?:{_CONNECTING.pattern})*+", re.I)


def is_connecting(text: str):
    """Whether the text names no subject, as in 那…呢 or "only …, please"."""
    return bool(_ONLY_CONNECTING.fullmatch(text))


def without_edits(text: str):
    """Return the words that neither change nor connect a condition."""
    return " ".join(_CONNECTING.sub(" ", _EDIT.sub(" ", text)).split())


def points_back(before: str, after: str):
    """Distinguish a link to the previous question from mere asking words."""
    links = {
        match.lastgroup
        for side in (before, after)
        for match in _CONNECTING.finditer(side)
    }
    return "back" in links and "instead" not in links


_NOT = (
    r"(?:n[’']t|\b(?:no[nt]?|nor|neither|never|nothing|none))\b"
    r"(?!\s+(?:but|before|after|later|earlier)\b)"
)
# A word that turns a request around, unlike 找不到 or "not before".
_NO = re.compile(
    r"[不別别勿非免厭厌討讨](?![到出])|拒[絕绝]|避免|除了?|\bhate\b"
    rf"|{_NOT}",
    re.I,
)
ALL_OF_IT = r"一[概律]|通通|[統统]{2}|全部?|[皆均]|任何|所有"
_FILLER = re.compile(rf"{ALL_OF_IT}|(?<![幫帮])我|[給给]我?|[為为]")
_LEADING_REFUSAL = re.compile(
    rf"{_RANGE_EXCLUSION_PREFIX.pattern}"
    r"|(?:(?<!\w)|[請请再煩烦就也都])[別别](?![墅人的])|不(?:想|希望|打算)",
    re.I,
)
_FOLLOWING_REFUSAL = re.compile(
    rf"{_RANGE_EXCLUSION_SUFFIX.pattern}|[不免別别](?![錯错限拘])\w{{1,2}}\s*$",
    re.I,
)
_REMOVES = (
    rf"{_CANCEL}|移掉|[丟丢棄弃]掉?|[刪删][掉除]?"
    r"|\b(?:remov|delet|drop|discard)\w*"
)
# To refuse a removal or a change is to keep the value: 不要拿掉 PDF.
# But "don't change to PDF" and 別換成 PDF refuse the value.
_KEEPS_OR_LOSES = re.compile(
    rf"(?P<keeps>{_KEEP}|留[著着下])|{_REMOVES}"
    r"|(?:[忘漏]|[能可][少缺]|[改變变動动換换]{1,2})[掉了]?(?![成為为用到])"
    r"|[把將将]\s*[改換换變变]"
    r"|\b(?:los|clear|chang|touch|forget|miss|cancel)\w*(?! to\b)"
    r"|\bgiv\w+\s+up\b",
    re.I,
)
_EDIT = re.compile(
    rf"{_KEEPS_OR_LOSES.pattern}|{_FILLER.pattern}|{_REST}|{_LINK}", re.I
)
_ONLY = r"[只僅仅限]|\b(?:only|just)\b"
_ONE_REFUSAL = re.compile(
    rf"{_LEADING_REFUSAL.pattern}|(?<!是)不是|{_NOT}|{_REMOVES}", re.I
)
# 有沒有 and 是不是 ask.
A_NOT_A = re.compile(r"(\w)[不沒没]\1")
# Beside these words, 不 does not reject the value itself: 有沒有 PDF,
# 其他不要, 不是只要 PDF.
_NO_REFUSAL = re.compile(
    rf"{A_NOT_A.pattern}|其[他它餘余]"
    rf"|\b(?:others?|else|rest|why|if|or|limit)\b|n[’']t\s+you\b|{_ONLY}",
    re.I,
)


def keeps_value(before: str, after: str):
    """Whether the message asks not to lose or change the value."""
    before, after = same_clause(before, after)
    text, at = before + after, len(before)
    alone = bool(re.search(rf"{_ONLY}|就[好行]", text, re.I))
    moved = re.search(r"[把將将]\s*$", before)
    for match in _KEEPS_OR_LOSES.finditer(text):
        # 不要把 PDF 換掉 refuses the change, but 不要 PDF 換別的 does not.
        first = 0 if moved or match.start() < at else at
        found = _NEGATED.search(text, first, match.start())
        refused = found if found and found["not"] else None
        start = (refused or match).start()
        between = text[match.end() : at] + text[at:start]
        # 只保留 PDF ends the other formats.
        kept = not (refused or alone) if match["keeps"] else refused
        if kept and is_connecting(between):
            return True
    return False


def count_refusals(before: str, after: str):
    """Count the refusals around a value: two in "no need to drop PDF"."""
    counted = [len(_ONE_REFUSAL.findall(side)) for side in (before, after)]
    rest = _ONE_REFUSAL.sub(" ", after)
    return sum(counted) + bool(_FOLLOWING_REFUSAL.search(rest))


def refusal(before: str, after: str) -> Literal["", "exclude", "undecided"]:
    """Say whether a refusal in the clause of a value rejects the value.

    It does if only connecting words stand between, as in 不要給我 PDF or
    PDF 我不要. In 不要匯出 PDF only the planner can tell.
    """
    before, after = same_clause(before, after)
    found: Literal["", "undecided"] = ""
    for side, words, nearest in (
        (before, _LEADING_REFUSAL, -1),
        (after, _FOLLOWING_REFUSAL, 0),
    ):
        if _NO_REFUSAL.search(side):
            continue
        parts = words.split(side)
        gaps = {parts[nearest], _NO.sub("", side)} - {side}
        if any(is_connecting(_FILLER.sub("", gap)) for gap in gaps):
            return "exclude"
        if parts[1:]:
            found = "undecided"
    return found


_REPLACES = re.compile(
    rf"(?:{REPLACEMENT}|改用|改?[換换])\s*$"
    r"|\b(?:switch|change|convert|replace)\b[^,.;]*\b(?:to|with|by)\s+$",
    re.I,
)


def replaces_others(before: str):
    """Whether 改成 or "switch to" leads to a value."""
    return bool(_REPLACES.search(before))


_ADDITION = (
    r"(?:(?<![參参])加[上入]?|增加|補上|补上"
    r"|(?<!不)[也還还](?:想|可以)?要?(?:看看|[看查找有])?"
    r"|\b(?:add(?:ing)?|also|plus)\b"
    r"(?:\s+(?:for|from|in|the|year|want|like|show|me|find|see|include)){0,3})"
)
_ADDED_BEFORE = re.compile(rf"{_ADDITION}\s*$", re.I)
_ADDED_AFTER = re.compile(
    r"\s*年?\s*的?\s*(?:也[要看查找]|\b(?:as\s+well|too)\b)", re.I
)


def adds_period(before: str, after: str):
    """Whether 也要 or "as well" asks for a second period."""
    return bool(_ADDED_BEFORE.search(before) or _ADDED_AFTER.match(after))


_ADDS_ON = re.compile(rf"{_ADDITION}|{_ADDED_AFTER.pattern}", re.I)


class Exclusions(NamedTuple):
    rejected: tuple[tuple[int, int], ...]
    added: tuple[tuple[int, int], ...]
    # The rejected spans of "neither A nor B".
    place_lists: tuple[tuple[int, int], ...]


@_memoize_for_turn
def exclusion_spans(text: str) -> Exclusions:
    """Read refusals and additions for the place and period readers.

    Keep the visitor's offsets. In 除了 X 以外，也要 Y the next clause
    adds to X. In "not X but Y" the visitor replaces X.
    """
    rejected, added, lists = set(), set(), set()
    for pattern in cues._EXCLUSIONS:
        for match in pattern.finditer(text):
            if not match["x"]:
                continue
            if _adds_on(match):
                added.add(match.span("x"))
            elif span := _refused_span(match):
                rejected.add(span)
                if match.groupdict().get("place_list"):
                    lists.add(span)
    return Exclusions(
        *(tuple(sorted(x)) for x in (rejected - added, added, lists - added))
    )


# A subject refusal must begin a clause. Keep a quoted title opaque,
# including punctuation inside it and a refusal immediately before it.
_CLAUSE_START = rf"(?:^|{DATE_CLAUSE.pattern}|[也而]|\band\b)"
_SUBJECT_REFUSAL = re.compile(
    rf"{_CLAUSE_START}\s*(?P<phrase>"
    rf"(?:(?P<between>除了)|{cues._REJECT}|{cues._REJECT_EN})\s*"
    rf"(?P<x>(?:(?!{_CLAUSE_START}|{cues._REJECT})[^()的]|、){{1,40}})"
    rf"(?(between)(?:以外|之外)|(?=$|{_CLAUSE_START}|的|{cues._REJECT})))",
    re.I,
)


_LISTED = re.compile(
    rf"\s*\band\s+(?!{_CONNECTING.pattern})(?:(?!{_CLAUSE_START})[^()])+", re.I
)


# More words that lead to a condition: "at the end of" 2018, "under" CC BY.
_LEADS = frozenset({"start", "beginning", "end", "under", "licensed"})


def listed_end(text: str, end: int, conditions: Sequence[int]):
    """Return where the birds end in "without frogs and birds".

    In "without frogs and show birds" or "without frogs and CSV", the refusal
    ends at the frogs. In "without frogs and birds in Taipei", the place
    ends the list after the birds. Conditions give the start of each field.
    """
    masked = with_breaks(text)
    while listed := _LISTED.match(masked, end):
        stop = min(
            (start for start in conditions if end <= start < listed.end()),
            default=listed.end(),
        )
        if stop < listed.end():
            # Leave the words that introduce the condition out of the list.
            tail = masked[end:stop].rstrip()
            for word in reversed(tail.split()):
                if not is_connecting(word) and word.lower() not in _LEADS:
                    return end + len(tail)
                tail = tail.removesuffix(word).rstrip()
            return end
        end = listed.end()
    return end


def subject_refusals(text: str):
    text = cues._TITLE_OR_QUOTE.sub(lambda m: "(" * len(m[0]), text)
    masked = with_breaks(text)
    for match in _SUBJECT_REFUSAL.finditer(masked):
        phrase = match["phrase"].strip()
        if _adds_on(match) or phrase.endswith("了"):
            continue
        tail = masked[match.end() :]
        if tail.startswith("的") and not is_connecting(tail[1:]):
            continue
        if not match["x"].strip():
            continue
        if phrase.casefold().startswith("not ") and (
            CONTRAST.match(text, match.end())
            or is_connecting(match["x"].split()[0])
        ):
            continue
        yield match.span("x"), phrase


def _adds_on(match: re.Match[str]):
    """Only an exception can introduce an addition. 不要 X，也要 Y
    still refuses X.
    """
    if not (
        match[0].endswith("外")
        or re.match(
            cues._APART, match.groupdict().get("phrase", match[0]), re.I
        )
    ):
        return False
    tail = match.string[match.end() :].lstrip(" ,，")
    if addition := _ADDS_ON.match(tail):
        return not _NO.match(tail, addition.end())
    return bool(_ADDS_ON.search(match["x"]))


def _refused_span(match: re.Match[str]):
    text = match.string
    start, end = match.span("x")
    if _NEGATED.search(text[: match.start()]):
        return None
    if text[start:end].rstrip().endswith("了"):
        return None
    if (join := _ADDED_BEFORE.search(text[start:end])) and _NO.match(
        text, end
    ):
        end = join.start() + start
    return start, end

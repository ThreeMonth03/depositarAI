"""Check local polarity around file operands with a closed cue vocabulary."""

import re
import unicodedata
from typing import Literal

from depositarai.api.conversation.dates.calendar_masking import DATE_CLAUSE
from depositarai.api.conversation.format_wording import (
    EXTENSION_LIST,
    FORMAT_WORD,
    LIST_SEPARATOR,
    STANDALONE_SUFFIX,
    extension_filter_operand,
    file_evidence_text,
    split_clauses,
)
from depositarai.api.conversation.wire.file_edits import format_word_values

from .wording import (
    ALL_OF_IT,
    count_refusals,
    keeps_value,
    refusal,
    same_clause,
)

_NEGATIVE = (
    r"\b(?:except(?:\s+for)?|other\s+than|rather\s+than|minus|without|"
    r"excluding|exclude|omit|skip|no|neither|nor|anything but|leave out|"
    r"(?:do not|don[’']t)\s+(?:require|include|use|want|need)|"
    r"(?<!whether\sor\s)not(?!\s+(?:only|just)\b))\b|"
    r"排除(?:清[單单])?(?:[換换改][成為为])?|除外|除了|不含|(?<!要)不要(?!只)|"
    r"不包括|不需要|不用|不必|不收|(?<![分特個])別(?:給我|用|要)|[无無]需|去掉|而[不非]是?|(?<!是)不是|略[過过]"
)
_WITHDRAW_VERBS = r"withdraw|remove|undo|lift|cancel|rescind"
_WITHDRAW_CHINESE = r"撤[回銷销掉]|移除|拿掉|取消|解除|(?P<chinese_clear>清除)"
_RESTRICTION_EN = (
    r"restrictions?|limits?|requirements?|rules?|constraints?|"
    r"filters?|exclusions?"
)
_RESTRICTION_ZH = r"限制|限定|[篩筛][選选]|[條条]件|要求|[規规]定|排除"

_WITHDRAW = (
    r"\b(?:(?:do not|don[’']t)\s+exclude|stop\s+excluding|drop|discard|"
    rf"{_WITHDRAW_VERBS}|"
    r"forget(?:\s+about)?|no longer(?: need|(?= only\b))|"
    r"no need to exclude|instead\s+of|"
    rf"in\s+place\s+of)\b|(?:取代|代替|替[代換换])(?![成為为])"
    rf"|(?:{_WITHDRAW_CHINESE})"
    r"(?:\s*(?:排除|只(?:收|要|限)|[僅仅]限))?|"
    r"(?:不(?:要|用|必)|別|别)\s*再?\s*排除|免排除|別再限制[為为]|[刪删](?:除|掉)"
)
_LEAD = re.compile(
    rf"(?:(?P<withdraw>{_WITHDRAW})|(?P<negative>{_NEGATIVE})|"
    r"(?P<ambiguous>\b(?:trade|clear)\b))"
    r"\s*(?:(?:the|my|any|all|of|against|on|for|to|only|files?|formats?|"
    rf"extensions?|suffixes?|{_RESTRICTION_EN})\s+|"
    rf"(?:對|对|副[檔档]名|格式|{_RESTRICTION_ZH})\s*)*$",
    re.I,
)
# A format that is not necessary loses its limit, but no file is unwanted.
UNNEEDED = r"(?:(?:isn|aren)[’']t|not)\s+(?:required|necessary)|unnecessary"
_FILE_NOUN = (
    r"^\s*(?:(?:files?|formats?|suffix|extension|filters?)\s+|"
    r"[檔档]案?|文[件檔档]|格式|副[檔档]名)*\s*"
)
_ENDED = re.compile(
    rf"{_FILE_NOUN}了\s*(?:[嗎吗呢吧]\s*)?(?:$|{DATE_CLAUSE.pattern})",
    re.I,
)
_TAIL = re.compile(
    _FILE_NOUN + r"(?:[（(]\s*|[;；]\s*這個請)?"
    r"(?:(?P<withdraw>\bfilters?\s+anymore\b|(?:先|就)?不(?:用|要|必)\s*排除|"
    rf"(?:(?:-only\s+)?(?:{_RESTRICTION_EN})\s+)?"
    r"(?:(?:can|should|must)\s+be\s+|(?:is|are)\s+)?"
    rf"\b(?:please\s+(?:{_WITHDRAW_VERBS}|drop|clear)|"
    r"removed|dropped|withdrawn|lifted|cancel(?:l)?ed|cleared|"
    r"(?:\w+\s+)*?come\s+off|no\s+longer\s+(?:needed|required|wanted)|"
    rf"{UNNEEDED})\b|"
    r"(?:[從从](?:接[受纳納]|允[許许]|包含)的副[檔档]名)?"
    rf"(?:的\s*)?(?:(?:[檔档]案|文件)?格式\s*)?"
    rf"(?:[篩筛][選选]|{_RESTRICTION_ZH})?\s*(?:[請请]\s*)?"
    rf"(?:{_WITHDRAW_CHINESE}|不要了|不用了))|"
    r"(?P<negative>\b(?:(?:is|are|to\s+be)\s+)?"
    r"(?:not\s+(?:needed|wanted|included)|excluded|left\s+out|omitted|out)\b|"
    r"(?:isn|aren)[’']t\s+(?:needed|wanted)\b|"
    r"(?:的\s*)?(?:[請请]\s*)?(?:先|就|也|都)?"
    r"(?:不[用要必選选]|不需要|除外|免用|排除|剔除)"
    r"(?=\s*(?:[嗎吗呢吧]\s*)?(?:$|\.(?!\w)|[,，、;；。!?！？)）]))|"
    r"[以之]外))",
    re.I,
)
_LIST = re.compile(
    rf"(?:\s*[,，])?(?:{LIST_SEPARATOR}|\s*(?:跟|以及|[還还]有|或[者是]|[&+]"
    r"|\bas\s+well\s+as\b)\s*)(?:(?:also|any|even)\b\s*)?",
    re.I,
)
_CONCESSIVE = re.compile(
    r"^\s*(?:[以之]?外)?[，,]?\s*(?:[也還还](?![不別别])|[再加])"
)
_OUTSIDE = re.compile(r"\s*[以之]?外")
_NEGATION = re.compile(_NEGATIVE, re.I)
_EXCEPTION = re.compile(r"\s*(?:except|other\s+than|rather\s+than|除了)", re.I)
_RESTRICTION = re.compile(
    rf"\b(?:{_RESTRICTION_EN})\b|{_RESTRICTION_ZH}", re.I
)
_RESTRICTION_TAIL = re.compile(
    rf"^\s*(?:-only\s+|(?:files?\s+)?formats?\s+|的\s*|(?:文件|[檔档]案)?格式\s*)*"
    rf"(?:\b(?:{_RESTRICTION_EN})\b|{_RESTRICTION_ZH})",
    re.I,
)
_COMMAND = re.compile(
    r"(?:^|[,.!?;，。！？；]|\b(?:and|but|then)\b|但(?:是)?|[並并]且|然[後后])"
    r"\s*(?:(?:from the (?:accepted|allowed|included) formats?\s+|"
    r"[從从]?(?:可接受|允[許许]|包含)的格式[裡里中]\s*))?"
    r"\s*(?:(?:please|just|now|(?:can|could|would) you)\s+|"
    r"[請请幫帮先把]\s*)*$",
    re.I,
)
_DIRECT_END = re.compile(
    r"^\s*(?:(?:files?|formats?|[檔档]案|文件|格式)\s*)?"
    r"(?:$|[,.!?;，。！？；]|\b(?:and|but|or)\b|但|或|[吧了])",
    re.I,
)
_ALL_OF_THEM = re.compile(rf"\s*我?(?:都|{ALL_OF_IT})")
# Words that take something away, whatever the subject of the search is.
_REJECTS = (
    r"[勿拒刪删濾滤剔掉]|\b(?:left|out|aside|rid|against|(?:exclud|skip|omit"
    r"|ignor|avoid|drop|remov|delet|discard|leav|hid)\w*)\b"
)
# Any word that could reject a value, also where no rule above reads it.
_REFUSAL = re.compile(
    rf"{_REJECTS}"
    r"|[不別别非無无沒没毋免棄弃除排略跳避扣少外厭厌討讨]|n[’']t\b"
    r"|\b(?:no[nrt]?|never|none|nothing|neither|without|except|minus|\w*less"
    r"|outside|instead|rather|other|apart|(?:hat|stop|dislik|unwant)\w*)\b",
    re.I,
)
# Words that ask for all but the value, as in 不是 PDF 的都不要.
_OTHER_THAN = (
    r"(?:不是|非|(?<!有)[沒没][有附]|(?:n[’']t|\b(?:not|non|without))"
    r"(?:\W+(?:an?|as|in|the))*)\W*$"
)
_EXCEPT = re.compile(
    r"除了|\b除(?!外)|[以之除]外|\b(?:except(?:ing)?|(?:other|rather)\s+than"
    r"|(?:apart|aside)\s+from|besides|unless)\b"
    r"|(?:thing|\b(?:all|files?|formats?|types?))\s+but\b"
    rf"|(?:\bif\b|[若如])(?=.*{_OTHER_THAN})",
    re.I,
)
_COMPLEMENT = re.compile(rf"{_EXCEPT.pattern}|{_OTHER_THAN}", re.I)
_EXCLUSION = re.compile(r"排除|exclu\w+", re.I)
_OPTIONAL = re.compile(
    r"(?:\bwhether\s+or\s+not|\bregardless\s+of(?:\s+whether)?|"
    r"\bno\s+matter\s+(?:if|whether)|不[論论管]|無論|无论)"
    r"(?:\s*(?:there\s+(?:is|are)|an?|the|any|有沒有|有没有))*\s*$",
    re.I,
)


def _tokens(text: str, field: str):
    if field == "formats":
        for token in FORMAT_WORD.finditer(text):
            yield token.span(), format_word_values(token[0])
    else:
        yield from _suffix_tokens(text)


def _suffix_tokens(text: str):
    listed = tuple(
        match
        for match in EXTENSION_LIST.finditer(text)
        if not _LEAD.fullmatch(match["values"])
    )
    for token in listed:
        yield (
            token.span("values"),
            tuple(
                value.removeprefix(".")
                for value in _LIST.split(token["values"])
            ),
        )
    for token in STANDALONE_SUFFIX.finditer(text):
        if not any(a.start() <= token.start() < a.end() for a in listed):
            yield token.span(), (token[0][1:],)


_KEEP_TAIL = re.compile(r"^\s*(?:留[著着]|保留|\bkept\b)", re.I)


def _member_cue(after: str, leading: re.Match[str] | None, has_next: bool):
    if _KEEP_TAIL.match(after):
        return None
    if has_next and _LEAD.search(after):
        return leading
    tail = _TAIL.match(after)
    if tail and leading and leading.lastgroup == "withdraw":
        return leading  # 取消 ZIP 排除 withdraws an exclusion.
    return tail or leading


def continues_list(between: str):
    """Whether 不要 ZIP 和 SHP has one polarity for both values."""
    return separates_values(between) and not re.search("[,，]", between)


def starts_list(text: str):
    return bool(_LIST.match(text))


def separates_values(between: str):
    return bool(_LIST.fullmatch(between))


def file_polarity(before: str, after: str):
    """Read direct polarity as a veto on the role of this single span."""
    lead = _LEAD.search(before)
    if _negated_complement(before, after) or _concessive_inclusion(
        lead, after
    ):
        return None
    cue = _member_cue(after, lead, has_next=False)
    if cue is None:
        return None
    if cue.lastgroup == "negative":
        # 不用 alone refuses a file. With a restriction or a change of
        # state (了), the visitor is ending a requirement instead.
        if not cue[0].startswith("不用"):
            return "exclude"
        if _RESTRICTION.search(cue[0]):
            return "remove"
        return "unneeded" if _ENDED.match(after) else "exclude"
    if cue[0].endswith("不用了"):
        return "unneeded"
    if (
        cue.lastgroup == "ambiguous" or cue["chinese_clear"]
    ) and not _scoped_withdrawal(cue, after):
        return None
    return "remove"


def overriding_cue(
    before: str, after: str, *, is_last: bool
) -> Literal["", "keep", "refused_twice", "unclear_refusal"]:
    """Read two negations, which together do not reject the value.

    不要拿掉 PDF keeps PDF. 除了 PDF 其他都不要 asks for PDF only.
    """
    if keeps_value(before, after):
        return "keep"
    if _negated_complement(before, after):
        return ""
    before, _ = _own_words(before, after)
    lead, tail = _LEAD.search(before), _TAIL.match(after)
    if any(cue and cue["withdraw"] for cue in (lead, tail)):
        # 不要排除 PDF and 取消 PDF 排除 are one refusal of an exclusion.
        before, after = _EXCLUSION.sub("", before), _EXCLUSION.sub("", after)
    if lead and lead["withdraw"]:
        # 取代 rejects the value, although it is no refusal elsewhere.
        before = _LEAD.sub(" no ", before)
    if not is_last:
        # In 要 CSV 不要 PDF, the refusal belongs to the next value.
        own, *rest = DATE_CLAUSE.split(after.rstrip(" ."))
        after = own if rest else ""
    if refused_twice(before, after):
        return "refused_twice"
    # 不是 PDF 也沒關係 and 除了 PDF 其他不限 have a word that may be one.
    rest = _all_but(before, after)
    return "unclear_refusal" if any(map(_REFUSAL.search, rest)) else ""


def _phrase(before: str, after: str):
    """Return the words around a value up to the next punctuation mark."""
    return DATE_CLAUSE.split(before)[-1], DATE_CLAUSE.split(after)[0]


def _all_but(before: str, after: str):
    """Return the words around 除了 PDF or 不是 PDF, or nothing."""
    phrase = _phrase(before, after)
    rest = tuple(_COMPLEMENT.sub(" ", side) for side in phrase)
    return () if rest == phrase else rest


def refused_twice(before: str, after: str):
    """Whether two refusals stand around a value, as in 不是 PDF 的都不要.

    An exception can stand in another clause: 其他的不要，PDF 除外.
    """
    before = re.split(r"[()（）]", before)[-1]
    after = re.split(r"[()（）]", after, maxsplit=1)[0]
    rest = _all_but(before, after)
    if not rest:
        return count_refusals(*same_clause(before, after)) > 1
    if any(re.search(_REJECTS, side, re.I) for side in rest):
        return True
    if any(map(_EXCEPT.search, _phrase(before, after))):
        rest = [_EXCEPT.sub(" ", side) for side in (before, after)]
    return count_refusals(*rest) > 0


def _own_words(before: str, after: str):
    """Drop the words that settle the polarity of the neighbouring values."""
    if file_polarity("", before) or keeps_value("", before):
        before = DATE_CLAUSE.split(before)[-1]
    return before, "" if file_polarity(after, "") else after


def nearby_refusal(before: str, after: str, *, is_last: bool):
    """Say what a refusal beside a file value means for this value.

    The words on each side end at another value.
    """
    if _negated_complement(before, after):
        # 不要 ZIP 以外的 wants ZIP.
        return ""
    if not _concessive_inclusion(_LEAD.search(before), after):
        # In 要 CSV 不要給我 PDF, the refusal belongs to the next value.
        ends = is_last or DATE_CLAUSE.search(after.rstrip(" ."))
        if found := refusal(before, after if ends else ""):
            return found
    doubt = any(
        _REFUSAL.search(words) or _EXCEPT.search(words)
        for words in _own_words(before, after)
    )
    return "unclear_refusal" if doubt else ""


def may_refuse(text: str):
    return bool(_REFUSAL.search(text))


def refuses_run(before: str, after: str, first: str, last: str):
    """Say whether a refusal of one end covers "CSV, PDF" to the other end.

    In 不要 ZIP，CSV 就好 and 要 CSV，PDF 不要 it covers one value.
    """
    if last == "exclude" and _ALL_OF_THEM.match(after):
        wanted = re.search(r"要|[給给]", [*split_clauses(before)][-1])
        return "unclear_refusal" if wanted else "exclude"
    if (first and _REFUSAL.search(before) and _DIRECT_END.match(after)) or (
        last and after.isascii() and _REFUSAL.search(after)
    ):
        return "unclear_refusal"
    return ""


def _scoped_withdrawal(cue: re.Match[str], after: str):
    if _RESTRICTION.search(cue[0]) or _RESTRICTION_TAIL.match(after):
        return True
    if cue.lastgroup == "ambiguous":
        return False
    if cue.re is _TAIL:
        return bool(
            re.match(r"\s*(?:$|[,.;!?，。；！？)])", cue.string[cue.end() :])
        )
    if re.match(r"(?:instead|in place|no (?:longer|need))\b", cue[0], re.I):
        return True
    return bool(
        _COMMAND.search(cue.string, 0, cue.start())
        and (_DIRECT_END.match(after) or _LIST.fullmatch(after))
    )


def _concessive_inclusion(lead: re.Match[str] | None, after: str):
    return _CONCESSIVE.match(after) and (
        lead and lead[0].lstrip().startswith("除了") or _OUTSIDE.match(after)
    )


_SUFFIX_PREFERENCE = re.compile(
    r"(?:\bprefer(?:ably)?|[優优]先|最好(?:有|是)?)\s*$", re.I
)


def optional_members(query: str, field: str):
    """Read optional or preferred operands without making them requirements."""
    text = file_evidence_text(query, field)
    return {
        value
        for (start, _), values in _tokens(text, field)
        if _OPTIONAL.search(text, 0, start)
        or field == "extensions"
        and _SUFFIX_PREFERENCE.search(text, 0, start)
        for value in values
    }


def _negated_complement(before: str, after: str):
    lead = _LEAD.search(before)
    if not (outside := _OUTSIDE.match(after)):
        if not (lead and _EXCEPTION.fullmatch(lead[0].strip())):
            return False
        scope = list(split_clauses(before[: lead.start()]))[-1]
        tail = _TAIL.match(after)
        return bool(
            scope.strip()
            and (
                _NEGATION.search(scope)
                or (tail and tail.lastgroup == "negative")
            )
        )
    # In "除了 X 以外的格式都不需要", X is outside the negated scope.
    scope = next(split_clauses(after[outside.end() :].lstrip(" ,，")))
    return bool(
        _NEGATION.search(scope)
        or lead
        and lead.lastgroup == "negative"
        and not _EXCEPTION.fullmatch(lead[0].strip())
    )


_SUFFIX_ALL = re.compile(
    r"^(?:only\s+)?(?:with\s+)?both\s+|^(?:同[時时]|必須|必须)(?:有|包含)?\s*|"
    r"\s*(?:都[要需](?:有)?|全部都要|are all required)$",
    re.I,
)
_SUFFIX_EDIT = re.compile(
    r"^(?:(?P<add>add\b|(?:再)?加[上入]|增列)"
    r"|(?P<replace>only exclude|只排除|排除(?:清單|清单)?改[成為为]"
    r"|replace (?:the )?(?:excluded|blocked) (?:extensions?|suffixes) with)"
    rf"|(?P<withdraw>(?:{_WITHDRAW_VERBS}) (?:the )?exclusion"
    rf"(?: of| on| for)?\b|(?:{_WITHDRAW_CHINESE})\s*排除))\s*",
    re.I,
)


_SUFFIX_MEMBER = re.compile(
    r"把?\s*(?P<zh>\.[a-z0-9]+)\s*(?:從|从)(?:接受的|允許的|包含的)"
    r"副[檔档]名(?:中)?(?:移除|拿掉)"
    r"|(?:remove|drop)\s+(?P<en>\.[a-z0-9]+)\s+from\s+"
    r"(?:the\s+)?(?:accepted|allowed|included)\s+(?:suffixes|extensions)",
    re.I,
)
_SUFFIX_ADD_OPTION = re.compile(
    r"副[檔档]名(?:可|可以)?(?:再)?(?:加|加入)\s*(\.[a-z0-9]+)"
    r"(?:\s*作為選項)?",
    re.I,
)
_SUFFIX_NOUN = re.compile(
    r"\s+(?:file\s+)?(?:suffix|extension)$|(?:的)?副[檔档]名$", re.I
)


_SUFFIX_REMOVE = re.compile(
    rf"(?:\b(?:remove|drop)\b|{_WITHDRAW_CHINESE})\s*", re.I
)


def _standalone_suffix_removal(clause: str):
    match = _SUFFIX_REMOVE.match(clause)
    return extension_filter_operand(clause[match.end() :]) if match else None


def suffix_operation(clause: str, *, checked: bool = True):
    clause = unicodedata.normalize("NFKC", clause).strip().rstrip(" .!?。")
    clause = re.sub(
        r"^file\s+(?=extensions?\b|suffix(?:es)?\b)", "", clause, flags=re.I
    )
    if checked and (member := _SUFFIX_MEMBER.fullmatch(clause)):
        return "remove", "any", ([member["zh"] or member["en"]], False)
    if checked and (removed := _standalone_suffix_removal(clause)):
        return "remove", "any", removed
    if checked and (addition := _SUFFIX_ADD_OPTION.fullmatch(clause)):
        return "add", "any", ([addition[1]], False)
    if match := _SUFFIX_EDIT.match(clause):
        payload = clause[match.end() :]
        if checked and match.lastgroup == "withdraw":
            payload = _SUFFIX_NOUN.sub("", payload)
            payload = re.sub(
                r"^(?:the\s+)?(?:files ending in\s+)?", "", payload, flags=re.I
            )
        return match.lastgroup, "any", extension_filter_operand(payload)
    stripped, count = _SUFFIX_ALL.subn("", clause)
    operand = extension_filter_operand(stripped)
    conjunctive = operand and re.search(r"\band\b|和|與|与|及", clause)
    return "set", "all" if count or conjunctive else "any", operand

"""Mask titles and quantities while preserving text offsets."""

import re

from .calendar_cache import _memoize_for_turn
from .calendar_eras import FISCAL_YEAR

BOOK_TITLE = re.compile(r"《[^》]+》|〈[^〉]+〉")
# Single quotes can also be apostrophes in English words.
QUOTED_TITLE = re.compile(
    rf'({BOOK_TITLE.pattern}|「[^」]*」|『[^』]*』|“[^”]*”|"[^"]*"'
    r"|‘.*?’(?![a-zA-Z0-9])|(?<![a-zA-Z0-9])'.*?'(?![a-zA-Z0-9]))"
)

_CATALOG_DATE_ROLE = re.compile(
    r"更新|發布|发布|上架|建立|出版|"
    r"\b(?:published|released|updated|modified|created|publication)\b",
    re.IGNORECASE,
)
FULL_STOP = r"\.(?=\s|$)"
# A sign must occupy a token edge. Dots, slashes and hyphens can join
# the parts of a name, identifier or date.
TOKEN_START = r"(?<![^\s,;、。!?()])"
TOKEN_END = rf"(?=$|[\s,;、。!?()]|{FULL_STOP})"
_CLAUSE_MARKS = ",;、。!?！？；，"
_ASKED = (
    r"(?:[不別别勿沒没無无要需想給给留只僅仅限]|可以|照[舊旧]|[維维]持|沿用"
    r"|改[成為为用找查看]|[換换]成|加[上入]|取消|[刪删]|拿掉|排除|除了"
    rf"|{_CATALOG_DATE_ROLE.pattern})"
)
DATE_CLAUSE = re.compile(rf"[{_CLAUSE_MARKS}]|{FULL_STOP}")
_VALUE_END = rf"[^{_CLAUSE_MARKS}的要找除掉消]"
# 但 can also begin a name, such as 但丁. So before a Chinese word it ends a
# clause only behind a space, or if something is asked after it. Behind a
# request or 的, an 也 can come first: 不要但丁也不要莫內 refuses both.
CONTRAST = re.compile(
    rf"(?P<whole>{QUOTED_TITLE.pattern}"
    r"|(?:thing|\b(?:all|files?|formats?|types?))\s+but\b(?!\s+not?\b))"
    r"|(?P<both>[不非]但)|(?<![\w-])but(?![\w-])"
    rf"|但(?:是|(?![\u3400-\u9fff])|[也還还]|(?<={_VALUE_END}\s但)"
    rf"|(?<={_VALUE_END}但)(?=[^{_CLAUSE_MARKS}但]*?{_ASKED})"
    rf"|(?=[^{_CLAUSE_MARKS}但也還还]*?(?:也可以|{_ASKED})))",
    re.I,
)
_PARENTHETICAL = re.compile(r"\([^()]*\)|（[^（）]*）")


def with_breaks(message: str):
    """Write "but" and 但 between two clauses as a mark of the same length.

    A part of a message can't tell them from "all but" or 但丁, so do this
    before a reader cuts the message.
    """

    def mark(match: re.Match[str]):
        if match["whole"]:
            return match[0]
        return (" " if match["both"] else ";").ljust(len(match[0]))

    return CONTRAST.sub(mark, message)


def same_clause(before: str, after: str):
    """Return the words of the clause on both sides of a value."""
    return (
        DATE_CLAUSE.split(before)[-1],
        DATE_CLAUSE.split(after, maxsplit=1)[0],
    )


def mask_parenthetical_breaks(text: str, breaks: re.Pattern[str]):
    """Keep clause breaks in parentheses from ending an outer negation."""
    return _PARENTHETICAL.sub(lambda m: breaks.sub(" ", m[0]), text)


_DATED_TITLE = re.compile(
    r"^\s*(?:年\s*)?(?:[\u3400-\u9fff]{0,8}(?:普[查査]|"
    r"[統统][計计][報报]告|年度[報报]告)|"
    r"(?:[a-z]+\s+){0,3}(?:census|annual report|survey report)\b)",
    re.I,
)
_COVERAGE_DATE = re.compile(
    r"涵[蓋盖]|覆[蓋盖]|[時时]間[範范][圍围]|\b(?:coverage|covering)\b", re.I
)


def catalog_date_clause(before: str, after: str):
    """Recognize a catalog date role anywhere in the date's own clause."""
    prefix, suffix = same_clause(before, after)
    clause = f"{prefix} {suffix}"
    return bool(
        _CATALOG_DATE_ROLE.search(clause)
        or _DATED_TITLE.match(suffix)
        and not _COVERAGE_DATE.search(clause)
    )


# Nothing but a count puts these words after a number.
_PLAIN_COUNTER = (
    r"(?:座(?![標标談谈位椅落])|幅(?![度員员])|[顆颗](?!粒)|[頁页](?!岩)|"
    r"坪(?![林頂顶])|[冊册](?![頁页])|篇(?!章)|[棵棟栋輛辆隻艘])(?![數数])"
)
# These words begin many subjects of recent years, such as 2016 家暴, but few
# of a year before 1900, such as 1895 條約.
_OLD_COUNTER = (
    r"(?:[個个]|[戶户](?![口籍外長长])|位(?![置於于元移])|"
    r"名(?![勝胜人稱称字單单錄录畫画將将家])|家(?![庭戶户族譜谱長长書书計计務务具])|"
    r"所(?![有在得屬属長长])|[間间](?![隔歇接])|[條条](?![約约例款件文])|"
    r"[處处](?![理分置方])|[種种](?!植(?!物)|[子族苗])|"
    r"本(?![土島岛地國国省草])|[頭头](?![城份屋前])|口(?![湖岸述])|株(?![式洲]))"
)
# Short classifiers can also begin a subject after a bare calendar year.
_RECORD_UNIT = (
    r"(?:[筆笔](?![記记录錄])|件(?![數数])|列(?![車车為为])|份(?![額额])|"
    r"[個个](?:案|樣本|样本|[資资]料集|人(?=\s*[,.;!?，。]|$)|"
    r"(?!人|[資资](?![源料])|\s*(?:年|月(?![台臺])|[週周](?!期)|"
    r"星期|[禮礼]拜|小[時时])))|"
    r"人次|人(?![口均民員员事力工文才體体身權权類类物])|次(?![世級级數数要序])|"
    r"[張张](?![貼贴力量])|[項项](?!目)|[組组](?![織织成合別别])|"
    rf"{_PLAIN_COUNTER}|"
    r"(?:樣本|样本)(?![數数]|[規规]模)|"
    r"(?:records?|rows?|samples?|observations?|entries|cases?|"
    r"participants?|items?)\b)"
)
_MEASUREMENT_UNIT = (
    r"(?:平方(?:公里|公尺|公分|米)|公頃|公顷|公畝|公亩|"
    r"公尺|公分|公里|公釐|毫米|米|公斤|公噸|公吨|元(?!旦)|%|"
    r"位元組|字[節节]|[像畫画]素|[萬万]畫素|"
    r"(?:(?:km|cm|mm|m)[²2³3]|[kmgt]i?b|bytes?|pixels?|"
    r"(?:kilo|centi|milli)?met(?:er|re)s?|hectares?|"
    r"dpi|ppi|px|mm|cm|km|m|ha|kg|kwh|mwh|ppm|°[cf])(?![a-z0-9_]))"
)
_MEASUREMENT_LABEL = (
    r"(?:[檔档]案大小|文件大小|解析度|分辨率|[長长]度|面[積积]|"
    r"\b(?:file size|resolution|length|area)\b)"
)
_COUNT_LABEL = (
    r"(?:[資资][料源]量|[資资]料[筆笔][數数]|[筆笔列行件][數数]|"
    r"(?:紀錄|記錄|记录|觀測|观测|案件|事件)[數数]|"
    r"(?:樣本|样本)[數数]量?|(?:[資资]料|樣本|样本)?[規规]模|[數数]量|"
    r"\b(?:(?:record|row|sample|observation|case|data\s*set) count|"
    r"(?:dataset|sample) size)\b)"
)
_COUNT_TOTAL = r"(?:[總总一]共|(?<!公)共)(?:有|[計计])?"
_COMPARISON_PREFIX = (
    r"(?:至少(?:\s*有)?|至多|最[多少]|不?超[過过]|不?[大小高低多少][於于]|不到|不足|"
    r"[<>≥≤]=?|\b(?:at least|at most|(?:no )?(?:more|less|fewer) than|"
    r"under|over|above|below|not (?:exceeding|above|below))\b)"
)
_COMPARISON_SUFFIX = (
    r"(?:以[上下]|或更[大小高低多少]|\bor (?:more|less|fewer)\b)"
)
_RANGE_START = r"(?:介[於于]|\bbetween\b)"
_COUNT_LIMIT = rf"(?:{_COMPARISON_PREFIX}|{_RANGE_START}|[約约])"
_COUNT_AMOUNT = r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?"
_AMOUNT_LINK = r"(?:到|至|[-~〜—–]|\bto\b)"
_BETWEEN_AMOUNTS = rf"\bbetween\s+{_COUNT_AMOUNT}\s+and\s+{_COUNT_AMOUNT}"
_AMOUNT_RANGE = (
    rf"(?:{_BETWEEN_AMOUNTS}"
    rf"|{_COUNT_AMOUNT}\s*{_AMOUNT_LINK}\s*{_COUNT_AMOUNT})"
)
_COUNT_RANGE = rf"(?:{_AMOUNT_RANGE}|{_COUNT_AMOUNT})"
_UNIT_GAP = r"\s*(?:[多餘余萬万億亿]\s*)?"
_COUNT_UNIT = rf"{_UNIT_GAP}(?:{_RECORD_UNIT}|{_MEASUREMENT_UNIT})"
_RECORD_SUFFIX = rf"{_UNIT_GAP}{_RECORD_UNIT}"
_DATASET_SUFFIX = r"\s+data\s*sets?\b"
# A bare year followed by "datasets" can name the requested vintage.
_LIMITED_DATASET_COUNT = (
    rf"(?:{_COUNT_LIMIT}\s*{_COUNT_RANGE}|{_BETWEEN_AMOUNTS}){_DATASET_SUFFIX}"
    rf"|(?<![a-z0-9_.]){_COUNT_RANGE}{_DATASET_SUFFIX}\s*{_COMPARISON_SUFFIX}"
)
_AMOUNT_END = r"(?![0-9.]|[-/][0-9]|\s*[年月日])"
# A long quotation is a run of spaces here, so each run is read once.
_LABEL_AMOUNT = (
    rf"{_COUNT_LABEL}\s*+(?:[:：]\s*+)?"
    rf"(?:(?:{_COUNT_LIMIT}|[為为是]|[<>=≥≤]{{1,2}}|\b(?:is|was|of)\b)\s*+)?"
    rf"{_COUNT_RANGE}{_AMOUNT_END}"
)
_LABELED_MEASUREMENT = (
    rf"{_MEASUREMENT_LABEL}\s*+(?:(?:[:：]|[為为是在]|\b(?:is|of)\b)\s*+)?"
    rf"(?:{_COUNT_LIMIT}\s*)?{_COUNT_RANGE}{_AMOUNT_END}"
)
# A plausible bare year needs wording that establishes a quantity.
# A symbol such as % is already distinct from the following word.
_PLAUSIBLE_YEAR = r"(?:1[89][0-9]{2}|20[0-9]{2}|2100)(?![0-9]|\.[0-9])"
_OLD_YEAR = r"1[0-8][0-9]{2}(?![0-9]|\.[0-9])"
# English has no counting words. "of 1650 street trees" counts the trees, but
# "1874 maps" can be the maps of 1874. A small word ends the noun phrase, as in
# "maps of 1895 across counties".
_NOUN_WORD = (
    r"(?!(?:and|or|but|to|in|on|at|by|for|from|of|with|without|the|a|an|is|are|"
    r"as|was|were|has|have|that|which|who|when|where|across|among|between|after|"
    r"before|until|through|during|near|around|along|under|over|about|against|"
    r"into|onto|via|per|plus|versus|vs|this|his|its|[a-z]+ing)\b)[a-z-]*"
)
_OLD_PLURAL_COUNT = (
    rf"(?:{_COMPARISON_PREFIX}\s*"
    r"|(?<!\bas\sof\s)(?<!\byear\sof\s)(?<=\b(?:of|at|on)\s)"
    r"|(?<=\bfor\s)|(?<=\bwith\s)|(?<=\bamong\s)|(?<=\bacross\s))"
    rf"{_OLD_YEAR}(?=\s+(?:{_NOUN_WORD}\s+){{0,2}}{_NOUN_WORD}"
    r"(?:[^\siu]s|men|people|children)\b)"
)
# 早於 1874 and 西元 1874 are dates. A range stays whole: 1700-1885 本草綱目.
_DATE_CUE = r"[-~〜—–到至自從从於于元]"
_NO_DATE_CUE = rf"(?<!{_DATE_CUE})(?<!{_DATE_CUE}\s)"
_UNIT_BOUNDARY = rf"(?:(?<!\w)|(?!\w)|(?={_COMPARISON_SUFFIX}))"
# A short classifier before a counted noun need not end a word.
_RECORD_NOUN = (
    r"(?:[資资]料|[紀记記][錄录]|[檔档]案|文件|[報报]告|[樣样]本|"
    r"[測测]站|文物|案件|作品|[調调]查|[計计][畫画划])"
)
_CLASSIFIED_RECORD_SUFFIX = (
    rf"{_UNIT_GAP}(?:{_PLAIN_COUNTER}"
    rf"|[筆笔個个份件項项](?=\s*(?:的\s*)?{_RECORD_NOUN}))"
)
# A measure can modify a noun with 的, as in 像素的圖片 or 公尺高的塔.
_EXPLICIT_MEASUREMENT_SUFFIX = (
    rf"{_UNIT_GAP}(?:[像畫画]素|公[尺里克斤]|度|"
    r"(?:pixels?|px|km|cm|mm|m|kg)(?![a-z0-9_]))"
    rf"(?:{_UNIT_BOUNDARY}|(?=\s*(?:的|[高寬宽長长重]\s*的)))"
)
_EXPLICIT_QUANTITY_SUFFIX = (
    rf"(?:{_RECORD_SUFFIX}{_UNIT_BOUNDARY}|{_CLASSIFIED_RECORD_SUFFIX}"
    rf"|{_EXPLICIT_MEASUREMENT_SUFFIX})"
)
_UNLABELED_QUANTITY = (
    rf"(?<![a-z0-9_.])(?:"
    rf"(?:{_COUNT_LIMIT}\s*{_COUNT_RANGE}|{_AMOUNT_RANGE}"
    rf"|(?!{_PLAUSIBLE_YEAR}){_COUNT_AMOUNT}){_COUNT_UNIT}"
    rf"|(?:{_COUNT_LIMIT}\s*|{_NO_DATE_CUE}){_OLD_YEAR}"
    rf"(?:{_UNIT_GAP}{_OLD_COUNTER}|{_RECORD_SUFFIX})"
    rf"|{_OLD_PLURAL_COUNT}"
    rf"|{_PLAUSIBLE_YEAR}(?:{_EXPLICIT_QUANTITY_SUFFIX}"
    rf"|{_UNIT_GAP}{_MEASUREMENT_UNIT}{_UNIT_BOUNDARY}))"
)
# 2024號測站 and "no. 2024" tell which one is meant, and not when.
_NUMBER_OR_YEAR = rf"(?:{_PLAUSIBLE_YEAR}|{_OLD_YEAR})"
_NUMBERED = (
    rf"(?:{_NUMBER_OR_YEAR}\s*[號号]"
    rf"|(?:[編编代站][號号碼码]|\b(?:no\.|number|id)|#)\s*+(?:[:：]\s*+)?"
    rf"{_NUMBER_OR_YEAR})"
)
_QUANTITY = re.compile(
    # A map scale such as 1:5000 has no year at its right end.
    rf"(?:(?<![0-9])1\s*[:：]\s*[0-9]{{3,}}(?![0-9]|\s*年)"
    rf"|(?:{_LABEL_AMOUNT}|{_LABELED_MEASUREMENT}"
    rf"|{_COUNT_TOTAL}\s*{_COUNT_RANGE}{_AMOUNT_END})(?:{_COUNT_UNIT})?"
    rf"|{_UNLABELED_QUANTITY}|{_LIMITED_DATASET_COUNT}|{_NUMBERED})"
    rf"(?:\s*{_COMPARISON_SUFFIX})?",
    re.IGNORECASE,
)
_TIME_AMOUNT_UNIT = (
    r"(?:(?:[個个]\s*)?[年月日天季週周]|(?:[個个]\s*)?星期|小[時时]|"
    r"[分秒][鐘钟]|\b(?:years?|months?|weeks?|days?|hours?|minutes?|seconds?)\b)"
)
_COMPARISON_VALUE = (
    rf"{_COUNT_AMOUNT}(?:{_COUNT_UNIT}|{_DATASET_SUFFIX}|"
    rf"(?![a-z0-9_.]|[-/][0-9]|\s*{_TIME_AMOUNT_UNIT}))"
)
_NUMERIC_COMPARISON = re.compile(
    rf"{_COMPARISON_PREFIX}\s*{_COMPARISON_VALUE}"
    rf"|(?<![a-z0-9_.]){_COMPARISON_VALUE}\s*{_COMPARISON_SUFFIX}"
    rf"|{_RANGE_START}\s*{_COMPARISON_VALUE}\s*(?:{_AMOUNT_LINK}|\band\b)"
    rf"\s*{_COMPARISON_VALUE}",
    re.IGNORECASE,
)


def without_titled_fiscal_years(query: str):
    """Mask fiscal years in titles for cue detection while preserving spans."""
    return BOOK_TITLE.sub(
        lambda title: FISCAL_YEAR.sub(
            lambda year: " " * len(year[0]), title[0]
        ),
        query,
    )


def without_titles(query: str):
    """Mask book titles without shifting the offsets of surrounding text."""
    return BOOK_TITLE.sub(lambda title: " " * len(title[0]), query)


@_memoize_for_turn
def _quantity_spans(query: str):
    return tuple(match.span() for match in _QUANTITY.finditer(query))


def without_quantities(query: str):
    """Mask recognized amounts and their limits without shifting date spans."""
    spans = _quantity_spans(query)
    if not spans:
        return query
    parts = []
    previous = 0
    for start, end in spans:
        parts.extend((query[previous:start], " " * (end - start)))
        previous = end
    parts.append(query[previous:])
    return "".join(parts)


def without_quoted_titles(text: str):
    """Mask quoted material without shifting the surrounding text."""
    return QUOTED_TITLE.sub(lambda quote: " " * len(quote[0]), text)

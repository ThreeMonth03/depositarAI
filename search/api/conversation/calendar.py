"""Bounded calendar normalization, not a general natural-language date parser.

Era conversion is arithmetic; lunar conversion is deliberately unsupported.
Never edits the original text used by the scope classifier. A single, ordinary
date can supply an exact interval; ranges/relative/excluded dates stay with the
planner. Ambiguity is a normal clarification, never a backend exception.
"""

import re
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import date
from functools import lru_cache, wraps
from typing import NamedTuple, TypeVar, cast

from search.planning.contract import checked_query
from search.planning.predicates import date_bounds

from .notice_codes import NoticeText, coded

_Parser = Callable[[str], object]
_ParserFunc = TypeVar("_ParserFunc", bound=_Parser)


class _TurnCache:
    def __init__(self) -> None:
        self.parsers: dict[_Parser, _Parser] | None = {}


_turn_cache: ContextVar[_TurnCache | None] = ContextVar(
    "calendar_turn_cache", default=None
)


@asynccontextmanager
async def calendar_turn_cache() -> AsyncIterator[None]:
    """Keep full-text parser results only while one turn is running."""
    cache = _TurnCache()
    token = _turn_cache.set(cache)
    try:
        yield
    finally:
        # Child tasks may still have a copy of the context.
        cache.parsers = None
        _turn_cache.reset(token)


def _memoize_for_turn(parse: _ParserFunc) -> _ParserFunc:
    @wraps(parse)
    def cached(query: str) -> object:
        cache = _turn_cache.get()
        parsers = cache.parsers if cache is not None else None
        if parsers is None:
            return parse(query)
        if parse not in parsers:
            parsers[parse] = lru_cache(maxsize=32)(parse)
        return parsers[parse](query)

    # The wrapper preserves the signature of the parser it wraps.
    return cast(_ParserFunc, cached)


_DIGITS = {c: i for i, c in enumerate("零一二三四五六七八九")}
_DIGITS.update({"〇": 0, "○": 0, "兩": 2, "两": 2})
_NUMBER = r"(?:[0-9]{1,4}|[零〇○一二三四五六七八九十百千兩两元]{1,7})"
_ROC = r"(?:中華民國|中华民国|民國|民国|R\.?O\.?C\.?)"
_CE = r"(?:西元|公元|西曆|西历|國曆|国历|公曆|公历)"
_SERIES_TITLE = re.compile(
    r"(?P<series>.+?)(?:[\s:：–—-]+|(?<=[\u3400-\u9fff]))"
    r"(?:(?P<era>民國|民国|西元|公元)\s*)?"
    r"(?P<year>[0-9]{2,4})\s*年(?:\s*(?P<month>[0-9]{1,2})\s*月)?"
)
_SERIES_FOLLOWUP = re.compile(
    rf"(?:我(?:手上|目前)(?:有|是)\s*(?P<anchor>{_NUMBER})\s*年"
    rf"\s*{_NUMBER}\s*月(?:份)?\s*的?\s*[,，]\s*)?"
    r"(?:那(?:麼|么)?\s*)?(?:請問\s*|有(?:沒[有]?)?\s*|想要\s*)?"
    rf"(?:(?P<year>{_NUMBER})\s*年|同年)"
    rf"(?:\s*(?P<month>{_NUMBER})\s*月(?:份)?)?"
    r"\s*(?:的\s*)?(?P<format>[A-Za-z]{2,8})?\s*"
    r"(?:呢|[嗎吗])?\s*[?？。]?",
    re.I,
)
# Inclusive civil bounds. Year precision intentionally accepts both era
# names in a transition year.
_JAPANESE_ERAS = {
    "明治": (date(1868, 10, 23), date(1912, 7, 29)),
    "大正": (date(1912, 7, 30), date(1926, 12, 24)),
    "昭和": (date(1926, 12, 25), date(1989, 1, 7)),
    "平成": (date(1989, 1, 8), date(2019, 4, 30)),
    "令和": (date(2019, 5, 1), date.max),
}
_ERA = rf"(?:{_ROC}|{_CE}|{'|'.join(_JAPANESE_ERAS)})"
_INVALID_ERA_DATE = (
    "日本年號或日期無效。請確認年號與年份，或直接輸入西元日期。"
)
_INVALID_CIVIL_DATE = "日期無效。請確認年月日，並註明民國或西元。"
_MALFORMED_ERA_YEAR = re.compile(
    rf"(?:{'|'.join(_JAPANESE_ERAS)})\s*(?:[-−]\s*{_NUMBER}|[0-9]{{5,}})\s*年"
)
# Reject the whole invalid operand before scanning can read its suffix as a
# separate, unmarked Gregorian year.
_MALFORMED_CIVIL_YEAR = re.compile(
    rf"(?:{_ROC}|{_CE})\s*(?:[-−]\s*(?:[0-9]+|{_NUMBER})|[0-9]{{5,}})"
    r"(?=\s*年(?!\s*[級级])|$)",
    re.IGNORECASE,
)
_DATE = re.compile(
    rf"(?:(?P<leading_month>{_NUMBER})\s*月(?:份)?\s*,?\s*)?"
    rf"(?:(?P<era>{_ERA})\s*)?(?P<year>{_NUMBER})"
    rf"(?:\s*年(?!\s*[級级])|(?(era)(?!{_NUMBER})|"
    r"(?(leading_month)(?<=[0-9]{4})(?![0-9])|(?!))))"
    rf"(?(leading_month)|(?:\s*(?P<month>{_NUMBER})\s*月"
    rf"(?:\s*(?P<day>{_NUMBER})\s*[日號号])?)?)"
    r"|(?<![0-9])(?P<iso>[0-9]{4}(?:-[0-9]{1,2}(?:-[0-9]{1,2})?"
    r"|/[0-9]{1,2}(?:/[0-9]{1,2})?)?)(?![0-9])",
    re.IGNORECASE,
)
_FISCAL_YEAR_OFFSETS = {
    "上一年度": -1,
    "上年度": -1,
    "去年度": -1,
    "前一年度": -1,
    "本年度": 0,
    "今年度": 0,
    "下一年度": 1,
    "下年度": 1,
}
FISCAL_YEAR = re.compile(
    "|".join(r"\s*".join(text) for text in _FISCAL_YEAR_OFFSETS)
)
BOOK_TITLE = re.compile(r"《[^》]+》|〈[^〉]+〉")
# Single quotes can also be apostrophes in English words.
QUOTED_TITLE = re.compile(
    rf'({BOOK_TITLE.pattern}|「[^」]*」|『[^』]*』|“[^”]*”|"[^"]*"'
    r"|‘.*?’(?![a-zA-Z0-9])|(?<![a-zA-Z0-9])'.*?'(?![a-zA-Z0-9]))"
)
_LUNAR = r"(?:農曆|农历|陰曆|阴历|舊曆|旧历|lunar(?:\s+calendar)?)"
_NUMERIC_DATE = r"[0-9]{4}(?:[-/][0-9]{1,2}){1,2}"
_LUNAR_DATE = re.compile(
    rf"{_LUNAR}\s*(?:的\s*)?(?:{_ROC}\s*)?"
    rf"(?:{_NUMBER}\s*(?:年|月|日)|{_NUMERIC_DATE}|正月|冬月|臘月|腊月|初[一二三四五六七八九十]|閏|闰)"
    rf"|(?:年|月|日|號|号)\s*[（(]?\s*{_LUNAR}(?=[）)\s]|$)"
    rf"|{_NUMERIC_DATE}\s*[（(]?\s*{_LUNAR}(?=[）)\s]|$)"
    rf"|(?:{_NUMBER})\s*年\s*{_LUNAR}\s*(?:全年|整年|資料|资料|期間|期间|$)",
    re.IGNORECASE,
)
_RELATIVE_PREFIX = re.compile(
    r"(?:最近|近期|過去|过去|未來|未来|近|前|後|后|每|連續|连续|第|"
    r"[這这那同某該该本上下]|為期|为期|長達|长达|相隔|至少|至多|最多|"
    r"超[過过]|不到|不足|[須须][滿满]|[約约])\s*$"
)
_RELATIVE_SUFFIX = re.compile(r"\s*(?:前|後|后|來|来|內|内)")
# The whole text between two dates of one range: 2025年到2020年, 2020-2025年.
_RANGE_LINK = re.compile(
    r"\s*(?:起\s*)?(?:倒推到|到|至|~|〜|—|–|-|"
    r"\b(?:(?:back|down)\s+to|to|through|until)\b)\s*",
    re.I,
)
# Short classifiers can also begin a subject after a bare calendar year.
_RECORD_UNIT = (
    r"(?:[筆笔](?![記记录錄])|件(?![數数])|列(?![車车為为])|份(?![額额])|"
    r"[個个](?:案|樣本|样本|[資资]料集|人(?=\s*[,.;!?，。]|$)|"
    r"(?!人|[資资](?![源料])|\s*(?:年|月(?![台臺])|[週周](?!期)|"
    r"星期|[禮礼]拜|小[時时])))|"
    r"人次|人(?![口均民員员事力工文才體体身權权類类])|次(?![世級级數数要序])|"
    r"[張张](?![貼贴力量])|[項项](?!目)|[組组](?![織织成合別别])|"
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
_LABEL_AMOUNT = (
    rf"{_COUNT_LABEL}\s*[:：]?\s*"
    rf"(?:{_COUNT_LIMIT}|[為为是]|[<>=≥≤]{{1,2}}|\b(?:is|was|of)\b)?"
    rf"\s*{_COUNT_RANGE}{_AMOUNT_END}"
)
_LABELED_MEASUREMENT = (
    rf"{_MEASUREMENT_LABEL}\s*(?:[:：]|[為为是在]|\b(?:is|of)\b)?\s*"
    rf"(?:{_COUNT_LIMIT}\s*)?{_COUNT_RANGE}{_AMOUNT_END}"
)
# A plausible bare year needs wording that establishes a quantity.
# A symbol such as % is already distinct from the following word.
_PLAUSIBLE_YEAR = r"(?:1[89][0-9]{2}|20[0-9]{2}|2100)(?![0-9]|\.[0-9])"
_UNIT_BOUNDARY = rf"(?:(?<!\w)|(?!\w)|(?={_COMPARISON_SUFFIX}))"
# A short classifier before a counted noun need not end a word.
_RECORD_NOUN = (
    r"(?:[資资]料|[紀记記][錄录]|[檔档]案|文件|[報报]告|[樣样]本|"
    r"[測测]站|文物|案件|作品|[調调]查|[計计][畫画划])"
)
_CLASSIFIED_RECORD_SUFFIX = (
    rf"{_UNIT_GAP}[筆笔個个份件項项](?=\s*(?:的\s*)?{_RECORD_NOUN})"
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
_EXPLICIT_QUANTITY_YEAR = re.compile(
    rf"(?<![a-z0-9_.])({_PLAUSIBLE_YEAR}){_EXPLICIT_QUANTITY_SUFFIX}",
    re.IGNORECASE,
)
_UNLABELED_QUANTITY = (
    rf"(?<![a-z0-9_.])(?:"
    rf"(?:{_COUNT_LIMIT}\s*{_COUNT_RANGE}|{_AMOUNT_RANGE}"
    rf"|(?!{_PLAUSIBLE_YEAR}){_COUNT_AMOUNT}){_COUNT_UNIT}"
    rf"|{_PLAUSIBLE_YEAR}(?:{_EXPLICIT_QUANTITY_SUFFIX}"
    rf"|{_UNIT_GAP}{_MEASUREMENT_UNIT}{_UNIT_BOUNDARY}))"
)
_QUANTITY = re.compile(
    rf"(?:(?:{_LABEL_AMOUNT}|{_LABELED_MEASUREMENT}"
    rf"|{_COUNT_TOTAL}\s*{_COUNT_RANGE}{_AMOUNT_END})(?:{_COUNT_UNIT})?"
    rf"|{_UNLABELED_QUANTITY}|{_LIMITED_DATASET_COUNT})"
    rf"(?:\s*{_COMPARISON_SUFFIX})?",
    re.IGNORECASE,
)
_RECORD_COUNT_CONDITION = re.compile(
    rf"{_LABEL_AMOUNT}(?:{_RECORD_SUFFIX})?"
    rf"|(?:{_COUNT_LIMIT}|{_COUNT_TOTAL})\s*{_COUNT_RANGE}{_RECORD_SUFFIX}"
    rf"|(?<![a-z0-9_.]){_COUNT_RANGE}{_RECORD_SUFFIX}\s*以[上下]"
    rf"|{_LIMITED_DATASET_COUNT}",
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
_SHARED_ERA_LINK = re.compile(
    rf"{_RANGE_LINK.pattern}|\s*(?:、|以及|及|和|與|与|或)\s*"
)
_EXACT_ERA_QUALIFIERS = (
    r"最近|近期|過去|过去|未來|未来|"
    r"更新|發布|发布|上架|建立|出版|學年|学年|"
    r"\b(?:last|past|next)\b"
)
_COMPLEX_TIME_QUALIFIERS = (
    rf"{_EXACT_ERA_QUALIFIERS}|半年|初|底|末|春|夏|秋|冬|季"
)
_COMPLEX_TIME = re.compile(
    rf"{_COMPLEX_TIME_QUALIFIERS}|"
    r"以前|以後|以后|之前|之後|之后|截至|截止[於于]|"
    r"起|至|到|從|从|不|排除|取消|移除|清除|去掉|以外|前|後|后|"
    r"[~～—]|\b(?:before|after|since|until|from|between|except|not)\b",
    re.IGNORECASE,
)
_EXACT_TIME_QUALIFIERS = re.compile(_COMPLEX_TIME_QUALIFIERS, re.I)
_ERA_QUALIFIERS = re.compile(_EXACT_ERA_QUALIFIERS, re.I)
_DATE_PREFIX = re.compile(
    r"(?:起|至|(?<![得不縮缩改換换])到|從|从|自|始[於于]|截至|截止[於于]|"
    r"排除|取消|移除|清除|去掉|以外|"
    r"\b(?:before|after|since|until|from|between|except|not)|"
    r"(?:最早|最[晚遲迟]|起算(?:年|日)?|起[點点])\s*(?:是|[為为]|在|:)?|"
    r"不(?:受)?限(?:制|定)?\s*[於于在]?|"
    r"(?:不[要必用須须需]|[別别]|毋[須须]|无需)\s*"
    r"(?:再\s*)?(?:只|[僅仅])?\s*(?:限(?:制|定)?|局限)\s*(?:在|[於于])?|"
    r"(?:不(?:要|想|用|必)?|[別别])\s*(?:再|只)?\s*"
    r"(?:查(?:找|[詢询]|看)?|找|搜(?:[尋寻]|索)|看|[納纳]入|使用)?)\s*$"
)
_DATE_SUFFIX = re.compile(
    rf"\s*(?:{_NUMBER}\s*[月日]|[-/～~—–]|"
    rf"(?:的\s*)?[前後后]\s*{_NUMBER}\s*(?:個|个)?\s*[年月日週周天]|"
    r"(?:以|之)[前後后来來內内]|以外|"
    r"(?:或(?:者)?|及|以及|和)\s*(?:(?:再|其)\s*)?"
    r"(?:更[早晚遲迟]|往[前後后]|[前後后]|更(?=\s|$))|"
    r"(?:[並并]?(?:非|不是)|不[必用須须需]|毋[須须]|无需)\s*(?:是\s*)?唯一|"
    r"起|[前後后]|[再另]?\s*到(?=\s*(?:[0-9]|今|[現现]在|目前|更))|"
    r"再\s*往[前後后]|"
    r"至(?:今|少|(?=的|\W|$))|"
    r"[初底末春夏秋冬季](?=的|\W|$)|[上下]?半年|季度|"
    r"\b(?:before|after|onwards?|or (?:earlier|later))\b)",
    re.IGNORECASE,
)
_PERIOD_REFERENCE = (
    rf"(?:(?:[這这那該该此])\s*(?:(?:一|1)\s*(?:[個个]\s*)?)?|"
    rf"(?:[單单]\s*)?{_NUMBER}\s*)"
    r"(?:年(?:份|度)?|月|日|天|[週周]|季)"
)
_SCOPE_GAP = r"[\s,.;。!?:、()]*"
# Scope wording can refer to a period from elsewhere in the turn.
_NONEXCLUSIVE_PERIOD = re.compile(
    r"(?:(?:[並并]?(?:非|不是)|[別别]|不[要必用須须需]|毋[須须]|无需)"
    r"\s*(?:再\s*)?(?:只|[僅仅]|光)?|不(?:只|[僅仅]|光|[單单])|不(?:受)?限)"
    rf"{_SCOPE_GAP}(?:(?:限(?:制|定)?|局限)(?:\s*[於于在])?|[於于在]|"
    rf"有|要|用|查(?:找|[詢询]|看)?|找|看|[納纳]入)?{_SCOPE_GAP}"
    rf"(?:{_PERIOD_REFERENCE})"
    rf"|{_PERIOD_REFERENCE}{_SCOPE_GAP}"
    r"(?:[並并]?(?:非|不是)|不[要必用須须需]|毋[須须]|无需)"
    r"\s*(?:是\s*)?唯一"
    r"|(?:[時时][間间]|日期|年份|年度|期[間间]|[範范][圍围])\s*不限"
    r"|(?:只|[僅仅])(?:是|算)\s*其中(?:的)?\s*一\s*(?:[個个]\s*)?年"
    r"|(?:(?:亦|也|都)?(?:可以?|能)|或(?:者)?(?:是)?)\s*(?:再\s*)?更[早晚遲迟]"
    r"|更[早晚遲迟]的?(?:年份|年度|日期|[時时][間间])"
    r"|(?:還|还|也|都|再)\s*(?:要|納入|纳入|涵[蓋盖]|包括)\s*"
    r"(?:其他|其[餘余])(?:年份|日期|期別|期别|[時时]段)"
    r"|\b(?:not (?:only|just|limited to) (?:the year |that year|\d{4})"
    r"|earlier or later)\b",
    re.IGNORECASE,
)
_UNRESOLVED_ONE_YEAR = re.compile(
    r"(?:[這这那該该此單单]|其中(?:的)?)\s*(?:一|1)\s*(?:[個个]\s*)?年"
)
_DETACHED_DATE_SCOPE = re.compile(
    r"(?:^|[,.;。!?:、()])\s*(?:也|都|另外)?\s*"
    r"(?:以前|之前|以[後后]|之[後后]|不限|不只|或\s*更[早晚遲迟]?)"
    r"\s*(?:也|都)?\s*(?:要|算|可以|可|納入|纳入)?\s*(?=[,.;。!?:、()]|$)"
)
_CUTOFF_CLAUSE = re.compile(
    r"(?:^|[,;。!?])\s*(?:資料涵蓋|资料涵盖)?\s*(?:截至|截止[至於于])\s*"
)
_CUTOFF_END = re.compile(r"\s*(?P<end_of_period>[底末])?\s*(?=[,;。!?]|$)")
_EXCLUDE_EARLIER_YEARS = re.compile(
    r"(?:^|[,;。!?])\s*(?:也|並|并|且|但)?\s*(?:不要|排除|不含)\s*"
    r"(?P<year>[0-9]{4})\s*年\s*(?:以前|之前)\s*的?\s*(?=[,;。!?]|$)"
)
_START_PREFIX = re.compile(
    r"(?:從|从|自|始於|始于|\b(?:since|from|starting(?:\s+on)?))\s*$",
    re.IGNORECASE,
)
_START_SUFFIX = re.compile(
    r"\s*(?:起|開始|开始|以後|以后|之後|之后|後|后|\bonward[s]?\b)",
    re.IGNORECASE,
)
_START_WORDS = re.compile(
    rf"(?:元旦|{_NUMBER}\s*[月日])\s*(?:起|開始|开始)|"
    r"\b(?:since|starting)\s+",
    re.IGNORECASE,
)
_TIME_WORDS = re.compile(
    rf"{_NUMBER}\s*(?:個|个)?\s*[月季週周天]|{_NUMBER}\s*[日號号]"
    rf"|元旦|年初|年[底末]|上半年|下半年|上一?年份|{FISCAL_YEAR.pattern}"
    r"|(?:農曆|农历|陰曆|阴历)\s*(?:正月|區間|区间|期間|期间)"
    r"|(?:取消|移除|清除|不限|不限制)\s*(?:時間|时间|日期|年份|期間|期间)"
    r"|(?:時間|时间|日期|年份|期間|期间)\s*(?:不限|不限制)"
    r"|\b(?:date range|any time|all years|no (?:date|time) limit|"
    r"(?:remove|clear) (?:the )?(?:time|date|year)(?: range| filter)?|"
    r"(?:first|second|third|fourth|last|this|next) quarter)\b",
    re.IGNORECASE,
)
YEAR_PART = re.compile(
    r"\s*(?:第?\s*(?P<quarter>[1-4一二三四])\s*季|(?P<half>[上下])半年)"
)
_YEAR_PART = re.compile(
    rf"{YEAR_PART.pattern}|\s*(?<![a-z0-9])Q(?P<quarter_code>[1-4])(?![a-z0-9])",
    re.IGNORECASE,
)
_SHARED_YEAR_MONTH = re.compile(
    rf"\s*(?:到|至|~|〜|–|—)\s*(?P<month>{_NUMBER})\s*月"
    rf"(?:\s*(?P<day>{_NUMBER})\s*[日號号])?"
)
_YEAR_TEXT = rf"(?:{_ERA}\s*)?{_NUMBER}\s*年"
_LUNAR_MONTH = rf"(?:(?:閏|闰)\s*)?(?:正|冬|臘|腊|{_NUMBER})\s*月"
_LUNAR_DAY = (
    rf"(?:初[一二三四五六七八九十]|(?:二十|三十|十|廿)[一二三四五六七八九]?|{_NUMBER})"
    r"(?:[日號号])?"
)
_LUNAR_ENDPOINT = (
    rf"(?:{_NUMERIC_DATE}|(?:{_YEAR_TEXT}\s*)?{_LUNAR_MONTH}"
    rf"(?:\s*{_LUNAR_DAY})?|{_YEAR_TEXT}|{_LUNAR_DAY})"
)
_LUNAR_RANGE_LINK = rf"(?:{_RANGE_LINK.pattern}|\s+to\s+)"
_LUNAR_RANGE = re.compile(
    rf"(?:{_YEAR_TEXT}\s*)?{_LUNAR}\s*(?:的\s*)?"
    rf"{_LUNAR_ENDPOINT}{_LUNAR_RANGE_LINK}"
    rf"(?:{_LUNAR}\s*)?{_LUNAR_ENDPOINT}"
    rf"|{_LUNAR_ENDPOINT}{_LUNAR_RANGE_LINK}{_LUNAR_ENDPOINT}\s*"
    rf"(?:[（(]\s*{_LUNAR}\s*[）)]|{_LUNAR}(?=\s|$))",
    re.IGNORECASE,
)
_LUNAR_SPAN = re.compile(
    rf"(?:{_YEAR_TEXT}\s*)?{_LUNAR}\s*(?:{_YEAR_TEXT}\s*)?"
    rf"{_LUNAR_MONTH}(?:\s*{_LUNAR_DAY})?"
    rf"|(?:{_YEAR_TEXT}\s*{_LUNAR}|{_LUNAR}\s*{_YEAR_TEXT})(?:全年|整年)?"
    rf"|{_YEAR_TEXT}(?:\s*{_NUMBER}\s*月(?:\s*{_NUMBER}\s*[日號号])?)?"
    rf"\s*[（(]\s*{_LUNAR}\s*[）)]",
    re.IGNORECASE,
)


def number(value):
    """Arabic, digit-by-digit Chinese, and
    ordinary Chinese numbers up to 9999.
    """
    if value == "元":
        return 1
    if value.isascii() and value.isdecimal():
        return int(value)
    if all(c in _DIGITS for c in value):
        return int("".join(str(_DIGITS[c]) for c in value))
    total, digit, previous_unit = 0, None, 10000
    for char in value:
        if char in _DIGITS:
            if digit not in (None, 0):
                raise ValueError("ambiguous numeral")
            digit = _DIGITS[char]
        elif char in "十百千":
            unit = {"十": 10, "百": 100, "千": 1000}[char]
            if unit >= previous_unit:
                raise ValueError("invalid numeral order")
            total += (1 if digit is None else digit) * unit
            digit, previous_unit = None, unit
        else:
            raise ValueError("unsupported numeral")
    return total + (digit or 0)


def fiscal_year_offset(text):
    """Return the calendar-year offset of a whole fiscal-year phrase."""
    return _FISCAL_YEAR_OFFSETS.get("".join(text.split()))


def without_titled_fiscal_years(query):
    """Mask fiscal years in titles for cue detection while preserving spans."""
    return BOOK_TITLE.sub(
        lambda title: FISCAL_YEAR.sub(
            lambda year: " " * len(year[0]), title[0]
        ),
        query,
    )


def without_titles(query):
    """Mask book titles without shifting the offsets of surrounding text."""
    return BOOK_TITLE.sub(lambda title: " " * len(title[0]), query)


@_memoize_for_turn
def _quantity_spans(query):
    return tuple(match.span() for match in _QUANTITY.finditer(query))


def without_quantities(query):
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


@dataclass(frozen=True)
class RangeCorrection:
    query: str
    bounds: tuple[str, str]
    before: str
    after: str
    coverage_only: bool


class _ReversedRange(NamedTuple):
    span: tuple[int, int]
    start: str
    end: str


@dataclass(frozen=True)
class CalendarText:
    query: str
    reason: str = ""
    message: str = ""
    notices: tuple[str, ...] = ()
    exact: str | None = None
    exact_context: tuple[str, str] | None = None
    literal: bool = False
    lunar_date: bool = False
    lunar_fallback_query: str | None = None
    english_range: tuple[str, str] | None = None
    edit_range: tuple[str, str] | None = None
    assumed_range: tuple[str, str] | None = None
    condition_text: str | None = None
    range_correction: RangeCorrection | None = None
    excluded_range: tuple[str, str] | None = None
    reversed_range: _ReversedRange | None = None


class InvalidEraDate(ValueError):
    """A year or civil date outside the named Japanese era's bounds."""


def _gregorian_year(year, era):
    if era in _JAPANESE_ERAS:
        first, last = _JAPANESE_ERAS[era]
        result = first.year + year - 1
        if not first.year <= result <= last.year:
            raise InvalidEraDate
        return result
    if year < 1:
        raise ValueError("nonpositive year")
    return year + 1911 if era == "roc" else year


def _duration(query, match):
    """Whether an unmarked year is a duration, as in 近3年 or 5年前."""
    return bool(
        _RELATIVE_PREFIX.search(query[: match.start()])
        or _RELATIVE_SUFFIX.match(query, match.end())
    )


@_memoize_for_turn
def _date_matches(query):
    # Keep the original matches and offsets for date scopes and corrections.
    quantities = _quantity_spans(query)
    matches = []
    for match in _DATE.finditer(query):
        if (
            match["iso"]
            and not _dated_iso(match)
            and any(
                start <= match.start() and match.end() <= end
                for start, end in quantities
            )
        ):
            continue
        matches.append(match)
    return tuple(matches)


def _civil_matches(query, inferred=()):
    matches = []
    for match in _date_matches(query):
        if match["year"] and (
            match["era"] or match.span() in inferred or _unmarked_year(match)
        ):
            matches.append(match)
        elif match["iso"] and (_dated_iso(match) or match[0] == query):
            matches.append(match)
    return matches


def _unmarked_year(match):
    try:
        written = match["year"]
        return (written.isascii() and len(written) == 4) or (
            number(written) >= 1000
        )
    except ValueError:
        return False


def _dated_iso(match):
    return "-" in match["iso"] or "/" in match["iso"]


def _short_year_value(query, match):
    raw = match["year"]
    year = number(raw)
    if year == 0:
        raise ValueError("zero year")
    if year < 10 and not (match["month"] or match["leading_month"]):
        # A small unmarked count of years commonly names a duration.
        return None
    if (
        len(raw) == 2
        and all(char in _DIGITS for char in raw)
        and _DIGITS[raw[0]] > 0
        and _DIGITS[raw[0]] + 1 == _DIGITS[raw[1]]
        and not (match["month"] or match["leading_month"])
    ):
        return None  # Adjacent counts such as 兩三年 describe a duration.
    if raw in {"百", "千", "一百", "一千"} and re.match(
        r"(?:古蹟|古迹|歷史|历史|老|樹|树|傳統|传统)", query[match.end() :]
    ):
        return None
    return year


def _short_year_eras(match):
    eras = []
    for era in ("roc", "ce"):
        try:
            _checked_civil_value(match, era)
        except ValueError:
            continue
        eras.append(era)
    return eras


def _inherited_eras(query):
    inferred = {}
    for first, last in _linked_date_pairs(query, _SHARED_ERA_LINK):
        for match, other in ((first, last), (last, first)):
            era = _inherited_era(query, match, other)
            if era:
                inferred[match.span()] = era
    return inferred


def _inherited_era(query, match, other):
    era = _era(other)
    if (
        not match["year"]
        or match["era"]
        or era is None
        or _unmarked_year(match)
        or _duration(query, match)
    ):
        return None
    if era in _JAPANESE_ERAS:
        if _RANGE_LINK.fullmatch(query, other.end(), match.start()):
            return era
        return None
    try:
        _checked_civil_value(other, era)
    except ValueError:
        return None
    return era


def _catalog_era(year, eras, coverage_years):
    if not coverage_years or "roc" not in eras:
        return None
    first, last = coverage_years
    if first <= year + 1911 <= last and not first <= year <= last:
        return "roc"
    return None


def _resolve_short_years(query, series_era=None, coverage_years=None):
    inferred = _inherited_eras(query)
    fiscal_years = list(FISCAL_YEAR.finditer(query))
    for match in _date_matches(query):
        if (
            not match["year"]
            or match["era"]
            or match.span() in inferred
            or _duration(query, match)
        ):
            continue
        if any(
            span.start() <= match.start() < span.end() for span in fiscal_years
        ):
            continue
        try:
            year = _short_year_value(query, match)
        except ValueError as error:
            return inferred, _invalid_short_year(query, error)
        if year is None or _unmarked_year(match):
            continue
        eras = _short_year_eras(match)
        era = series_era or _catalog_era(year, eras, coverage_years)
        if era in eras:
            inferred[match.span()] = era
        elif len(eras) == 1:
            inferred[match.span()] = eras[0]
        else:
            return inferred, _short_year_question(query, match, year, eras)
    return inferred, None


def series_title_period(title, roc_coverage):
    """Identify a dated series title and verify any short year separately."""
    match = _SERIES_TITLE.fullmatch(title)
    if not match:
        return None
    year = int(match["year"])
    era = "roc" if len(match["year"]) < 4 else "ce"
    if match["era"] and (match["era"] in {"民國", "民国"}) != (era == "roc"):
        return None
    try:
        day = date(
            year + (1911 if era == "roc" else 0),
            int(match["month"] or 1),
            1,
        )
    except ValueError:
        return None
    period = day.isoformat()[: 7 if match["month"] else 4]
    if era == "roc" and (
        not roc_coverage
        or roc_coverage["start"] != period
        or roc_coverage["end"] != period
    ):
        return None
    return match["series"].casefold(), era, period


def series_followup(query):
    """Read only follow-ups consisting of an issue date and optional format."""
    match = _SERIES_FOLLOWUP.fullmatch(query)
    if not match or not (year := match["year"] or match["anchor"]):
        return None
    try:
        short = 0 < number(year) < 1000
    except ValueError:
        return None
    if not short:
        return None
    month = f"{match['month']}月" if match["month"] else ""
    return f"{year}年{month}", match["format"]


def _invalid_short_year(query, error):
    message = (
        "年份不能為零。請寫出民國或西元年份。"
        if str(error) == "zero year"
        else "年份是哪一年？請用數字寫出民國或西元年份。"
    )
    return CalendarText(query, "invalid_date", message)


def _short_year_question(query, match, year, eras):
    if not eras:
        return CalendarText(query, "invalid_date", "日期無效。請確認年月日。")
    return CalendarText(
        query,
        "ambiguous_era",
        f"「{match['year']}年」是民國還是西元？"
        f"請回覆「民國{year}年」（西元{year + 1911}年）"
        f"或「西元{year}年」。",
    )


def _normalize_civil_matches(query, matches, inferred=None):
    replacements, dates, notices = [], [], []
    for match in matches:
        if match["iso"]:
            value = _civil_value(match, None)
            if value != match[0]:
                replacements.append((match.start(), match.end(), value))
        else:
            era = _era(match) or (inferred or {}).get(match.span())
            value = _checked_civil_value(match, era)
            if era == "roc" or era in _JAPANESE_ERAS:
                notices.append(
                    coded(
                        "calendar_converted",
                        f"{match[0]}已換算為西元 {value}；"
                        "月份與日期按國曆處理。",
                        value=match[0],
                        date=value,
                        inferred=False,
                    )
                )
            text = value + ("年" if len(value) == 4 else "")
            replacements.append((match.start(), match.end(), text))
        date_bounds(value)
        dates.append(value)
    normalized = query
    for start, end, value in reversed(replacements):
        normalized = normalized[:start] + value + normalized[end:]
    normalized = checked_query(normalized)
    return normalized, dates, notices


def coverage_cutoff(calendar):
    """Read a civil coverage cutoff independently of its lower bound."""
    if calendar.reason or calendar.lunar_date:
        return None
    text = calendar.query
    prefix = _CUTOFF_CLAUSE.search(text)
    if prefix is None:
        return None
    match = _DATE.match(text, prefix.end())
    suffix = match and _CUTOFF_END.match(text, match.end())
    if not suffix:
        return None
    try:
        _, dates, _ = _normalize_civil_matches(text, [match])
        _, high, precision = date_bounds(dates[0])
    except ValueError:
        return None
    if suffix["end_of_period"] and precision == "day":
        return None
    return date.fromordinal(high).isoformat()


def exclusion_lower_bound(calendar, *, standalone=False):
    """Read a single, explicitly negated before-year coverage clause."""
    if calendar.reason or calendar.lunar_date:
        return None
    query = without_titles(calendar.query)
    if standalone:
        match = _EXCLUDE_EARLIER_YEARS.fullmatch(
            calendar.query.rstrip(" .!?。")
        )
    else:
        match = _EXCLUDE_EARLIER_YEARS.search(query)
    if match and len(stated_years(query)) == 1:
        return match["year"]
    return None


def coverage_start(calendar, planned_start, committed_start, cutoff):
    """Read the cutoff's start, including a separately worded lower bound."""
    text = calendar.query
    for match, _ in stated_years(text):
        if _start_word(text, match):
            _, dates, _ = _normalize_civil_matches(text, [match])
            return dates[0]
    if _START_WORDS.search(text):
        # The cutoff supplies the year for a named New Year's Day start.
        new_year = cutoff[:4] + "-01-01"
        if (
            re.search(r"元旦\s*(?:起|開始|开始)", text)
            and planned_start is not None
            and date_bounds(planned_start)[0] == date_bounds(new_year)[0]
        ):
            return planned_start
        raise ValueError("the coverage start must resolve to an explicit date")
    return committed_start


def _start_word(text, match):
    return _START_PREFIX.search(text[: match.start()]) or _START_SUFFIX.match(
        text, match.end()
    )


def _civil_year(query, match):
    if match["iso"]:
        # Skip serials and suffix tokens with a four-digit component.
        if re.search(r"[a-z0-9_.]$", query[: match.start()], re.I) or re.match(
            r"[a-z0-9_]", query[match.end() :], re.I
        ):
            return None
        return int(match["iso"][:4])
    era, year = _era(match), number(match["year"])
    if era or (
        _unmarked_year(match)
        and not _RELATIVE_PREFIX.search(query[: match.start()])
    ):
        return _gregorian_year(year, era)
    return None


def stated_years(query):
    """Find whole year/date literals, keeping their spans for range wording."""
    found = []
    for match in _date_matches(query):
        try:
            year = _civil_year(query, match)
        except ValueError:
            continue
        if year is not None and 1 <= year <= 9999:
            found.append((match, year))
    return found


def explicit_quantity_years(query):
    """Return year-shaped numerals used in explicit counts or measurements."""
    return {match[1] for match in _EXPLICIT_QUANTITY_YEAR.finditer(query)}


def quantity_only_evidence(query, evidence, *, incidental_only=False):
    """Whether every occurrence of a quotation belongs to an amount."""
    text = without_quoted_titles(query)
    if not evidence.strip() or evidence not in text:
        return False
    amounts = tuple(
        (start, noun.end() if noun else end)
        for start, end in _quantity_spans(text)
        for noun in (_RECORD_NOUN_AFTER_AMOUNT.match(text, end),)
    )
    if incidental_only:
        limits = tuple(
            match.span()
            for pattern in (_RECORD_COUNT_CONDITION, _NUMERIC_COMPARISON)
            for match in pattern.finditer(text)
        )
        amounts = tuple(
            (start, end)
            for start, end in amounts
            if not any(low < end and start < high for low, high in limits)
        )
    return all(
        any(
            start <= match.start() and match.end() <= end
            for start, end in amounts
        )
        for match in re.finditer(re.escape(evidence), text)
    )


_RECORD_NOUN_AFTER_AMOUNT = re.compile(rf"\s*(?:的\s*)?{_RECORD_NOUN}")


def stated_record_counts(query):
    """Return explicit record-count conditions omitted from retrieval."""
    matches = _RECORD_COUNT_CONDITION.finditer(query)
    return tuple(dict.fromkeys(match[0] for match in matches))


def compares_quantities(query, *, evidence=None):
    """Recognize numeric limits outside stated dates and titled works."""
    text = without_titles(query)
    for match, _ in reversed(stated_years(text)):
        text = text[: match.start()] + "#" + text[match.end() :]
    if evidence is None:
        return bool(_NUMERIC_COMPARISON.search(text))
    quoted = re.compile(rf"(?<!\d){re.escape(evidence)}(?!\d)")
    return any(
        quoted.search(match[0]) for match in _NUMERIC_COMPARISON.finditer(text)
    )


def time_wording(query):
    """Whether the latest text supplies literal or calendar time wording."""
    return bool(
        stated_years(query)
        or _TIME_WORDS.search(without_titled_fiscal_years(query))
        or _YEAR_PART.search(query)
    )


_TIME_ONLY_PART = re.compile(
    rf"(?:的\s*)?(?P<open>\(\s*)?(?:{_YEAR_PART.pattern})"
    r"(?(open)\s*\))",
    re.IGNORECASE,
)
_TIME_ONLY_OTHER = re.compile(
    rf"(?:第|上(?:一)?|下(?:一)?)\s*{_NUMBER}\s*年|上一?年"
    rf"|(?:前|後|后)\s*{_NUMBER}\s*[年月日週周天]"
    rf"|{_NUMBER}\s*月(?:\s*{_NUMBER}\s*[日號号])?|最近|近期"
)


def time_qualifier(text):
    """Whether an entire suffix is a quarter or half-year qualifier."""
    return bool(_TIME_ONLY_PART.fullmatch(text.strip()))


def half_year_qualifier(text):
    match = _TIME_ONLY_PART.fullmatch(text)
    return bool(match and match["half"])


_DATE_EDIT = (
    r"(?:改查|改看|改成|改[為为]|[換换]成|[縮缩]到|只查|只要|"
    r"(?:把\s*)?(?:日期|時間|时间)\s*(?:改[為为成]|[縮缩]到))"
)
_DATE_EDIT_PREFIX = re.compile(rf"^{_DATE_EDIT}\s*")
_BEFORE_DATE_EDIT = re.compile(rf"{_DATE_EDIT}\s*$")


def date_edit_text(query):
    """Remove only the prefix and punctuation of a possible date reply."""
    return _DATE_EDIT_PREFIX.sub("", query.rstrip(" .!?。")).strip()


def civil_day_edit(query):
    """Parse a whole calendar day reply, including a nonexistent day."""
    text = date_edit_text(query)
    match = _DATE.fullmatch(text)
    if match and (
        match["day"] or (match["iso"] or "").replace("/", "-").count("-") == 2
    ):
        return calendar_text(text)
    return None


def invalid_era_literal(query):
    """Explain an invalid Japanese date given on its own."""
    match = _DATE.fullmatch(query)
    if (match and _era(match) in _JAPANESE_ERAS) or (
        _MALFORMED_ERA_YEAR.fullmatch(query)
    ):
        parsed = calendar_text(query)
        if parsed.reason == "invalid_date":
            return parsed.message
    return None


def civil_time_only(text):
    """Whether the entire text names a civil period, without a subject."""
    if (
        literal_interval(text)
        or time_qualifier(text)
        or _LUNAR_SPAN.fullmatch(text)
    ):
        return True
    match = _DATE.match(text)
    if match and time_qualifier(text[match.end() :]):
        return True
    return bool(
        (match and match.end() == len(text))
        or _TIME_ONLY_OTHER.fullmatch(text)
    )


def _civil_value(match, year):
    if value := match.groupdict().get("iso"):
        if "/" in value:
            year_text, *rest = value.split("/")
            return "-".join([year_text, *(part.zfill(2) for part in rest)])
        return value
    parts = [f"{year:04d}"]
    month = match.groupdict().get("leading_month")
    if month:
        parts.append(f"{number(month):02d}")
    parts.extend(
        f"{number(match[part]):02d}"
        for part in ("month", "day")
        if match[part]
    )
    return "-".join(parts)


def _checked_civil_value(match, era):
    try:
        value = _civil_value(
            match, _gregorian_year(number(match["year"]), era)
        )
        low, high, precision = date_bounds(value)
    except ValueError as error:
        if era in _JAPANESE_ERAS:
            raise InvalidEraDate from error
        raise
    if era in _JAPANESE_ERAS and precision != "year":
        first, last = _JAPANESE_ERAS[era]
        if high < first.toordinal() or low > last.toordinal():
            raise InvalidEraDate
    return value


def _year_part_bounds(year, part):
    quarter = part["quarter"] or part["quarter_code"]
    if quarter:
        first = 3 * number(quarter) - 2
        last = first + 2
    else:
        first = 1 if part["half"] == "上" else 7
        last = first + 5
    return date_bounds(f"{year:04d}-{first}")[0], date_bounds(
        f"{year:04d}-{last}"
    )[1]


def half_year_reply(pending: str, reply: str) -> tuple[str, str] | None:
    """Resolve a pending half-year with an explicit civil year."""
    part = _TIME_ONLY_PART.fullmatch(date_edit_text(pending))
    text = date_edit_text(reply)
    if part is None or not part["half"] or not _DATE.fullmatch(text):
        return None
    year = calendar_text(text)
    if not year.literal or not year.exact or len(year.exact) != 4:
        return None
    start, end = _year_part_bounds(int(year.exact), part)
    return date.fromordinal(start).isoformat(), date.fromordinal(
        end
    ).isoformat()


def _civil_period(query, match, year):
    value = _civil_value(match, year)
    start, end, precision = date_bounds(value)
    if precision == "year":
        return _stated_year_subperiod(query, match, year) or (start, end)
    return start, end


def _stated_year_subperiod(query, match, year):
    if part := _YEAR_PART.match(query, match.end()):
        return _year_part_bounds(year, part)
    if not match["year"]:
        return None
    if bounds := _compact_month_bounds(query, match, year):
        return bounds
    if season := _SEASON_AFTER_YEAR.match(query, match.end()):
        return _month_bounds(year, *_SEASONS[season[1]])
    return None


def _compact_month_bounds(query, match, year):
    if not match["year"] or match["month"]:
        return None
    months = _COMPACT_MONTH_RANGE.match(query, match.end())
    if months and not months["day"]:
        return _month_bounds(
            year, number(months["first"]), number(months["month"])
        )
    return None


def _month_bounds(year, first, last):
    if 1 <= first <= last <= 12:
        return date_bounds(f"{year:04d}-{first:02d}")[0], date_bounds(
            f"{year:04d}-{last:02d}"
        )[1]
    return None


def stated_year_parts(query, year):
    """Use the reference year for quarter or half-year cues without a year."""
    date_ends = {match.end() for match, _ in stated_years(query)}
    return {
        _year_part_bounds(year, part)
        for part in _YEAR_PART.finditer(query)
        if part.start() not in date_ends
    }


def stated_month_ranges(query):
    """Use the written year for an end month that shares the start year."""
    ranges = set()
    for match, year in stated_years(query):
        if bounds := _compact_month_bounds(query, match, year):
            ranges.add(bounds)
        end = _SHARED_YEAR_MONTH.match(query, match.end())
        if not end:
            continue
        try:
            start, _, precision = date_bounds(_civil_value(match, year))
            last = date_bounds(_civil_value(end, year))[1]
        except ValueError:
            continue
        if precision == "month" and start <= last:
            ranges.add((start, last))
    return ranges


def stated_days(query):
    """Yield explicit civil days and the literal wording that follows."""
    for match, year in stated_years(query):
        try:
            start, _, precision = date_bounds(_civil_value(match, year))
        except ValueError:
            continue
        if precision == "day":
            yield start, query[match.end() :]


def stated_civil_periods(query):
    """Read explicit civil dates and periods as ordinal bounds."""
    dates = stated_years(query)
    years = {match.span(): year for match, year in dates}
    periods, endpoints = set(), set()
    for first, last in _range_pairs(query):
        first_span, last_span = first.span(), last.span()
        try:
            if first_span in years and last_span in years:
                low = _civil_period(query, first, years[first_span])[0]
                high = _civil_period(query, last, years[last_span])[1]
            else:
                start = _range_endpoint(query, first, last)
                end = _range_endpoint(query, last, first)
                if start is None or end is None:
                    continue
                low, high = date_bounds(start)[0], date_bounds(end)[1]
        except ValueError:
            continue
        periods.add((low, high))
        endpoints.update((first_span, last_span))
    for match, year in dates:
        if match.span() in endpoints:
            continue
        try:
            periods.add(_civil_period(query, match, year))
        except ValueError:
            continue
    return periods


def stated_date_literals(query):
    """Return the written civil dates with their individual ordinal bounds."""
    years = {
        match.span(): (match, year)
        for match, year in stated_years(query)
        if _written_date(query, match)
    }
    inferred, _ = _resolve_short_years(query)
    for match in _DATE.finditer(query) if inferred else ():
        span = match.span()
        if (era := inferred.get(span)) is None:
            continue
        try:
            years[span] = match, _gregorian_year(number(match["year"]), era)
        except ValueError:
            continue
    for _, (match, year) in sorted(years.items()):
        try:
            yield match, _civil_period(query, match, year)
        except ValueError:
            continue
        if (match["month"] or "-" in (match["iso"] or "")) and (
            end := _SHARED_YEAR_MONTH.match(query, match.end())
        ):
            try:
                yield end, date_bounds(_civil_value(end, year))[:2]
            except ValueError:
                continue


def _written_date(query, match):
    if match["year"] or _dated_iso(match) or match.start() == 0:
        return True
    # A bare number glued to a topic can be part of its name.
    return (
        not query[match.start() - 1].isalnum()
        or query[match.end() :].startswith("的")
        or _adjacent_date_modifier(without_quantities(query), match)
    )


def _range_pairs(query):
    """Yield consecutive date matches joined only by a range connector."""
    return _linked_date_pairs(query, _RANGE_LINK)


def _linked_date_pairs(query, connector):
    matches = _date_matches(query)
    for first, second in zip(matches, matches[1:]):
        if connector.fullmatch(query, first.end(), second.start()):
            yield first, second


def _era(match):
    era = match["era"]
    if not era or era in _JAPANESE_ERAS:
        return era
    return "roc" if re.fullmatch(_ROC, era, re.IGNORECASE) else "ce"


def _range_endpoint(query, match, other):
    """One endpoint as a Gregorian date, or None when it is not one.

    An unmarked short year takes the other endpoint's explicit civil era.
    A bare four-digit number needs a marked date at the other endpoint.
    """
    if match["iso"]:
        marked = other["year"] or _dated_iso(other)
        if not _dated_iso(match) and not marked:
            return None
        value = _civil_value(match, None)
    else:
        era, year = _era(match), number(match["year"])
        if era is None and _duration(query, match):
            return None
        if era is None:
            era = _inherited_era(query, match, other)
        if year < 1 or (era is None and not _unmarked_year(match)):
            return None
        return _checked_civil_value(match, era)
    date_bounds(value)
    return value


def _reversed_range(query: str) -> _ReversedRange | None:
    """Return (span, start, end) of the first range written later first.

    The span covers both dates; start and end are the Gregorian endpoints
    in the order the user most likely meant. Invalid dates are left to the
    ordinary date checks.
    """
    for first, second in _range_pairs(query):
        try:
            later = _range_endpoint(query, first, second)
            earlier = _range_endpoint(query, second, first)
        except ValueError:
            continue
        connector = " ".join(
            query[first.end() : second.start()].lower().split()
        )
        if connector in {"back to", "down to"}:
            later, earlier = _stated_range_bounds(query, first, second) or (
                None,
                None,
            )
        if (
            later
            and earlier
            and date_bounds(later)[0] > date_bounds(earlier)[1]
        ):
            return _ReversedRange(
                (first.start(), second.end()), earlier, later
            )
    return None


def _date_text(value):
    year, *parts = value.split("-")
    # Four digits distinguish a civil year from an unmarked short year.
    rest = [f"{int(part)} {unit}" for part, unit in zip(parts, "月日")]
    return " ".join([f"{year} 年", *rest])


def range_text(start, end):
    """A range of two checked dates, or one date, as a reply shows it."""
    for value in (start, end):
        date_bounds(value)
    if start == end:
        return _date_text(start)
    if len(start) == len(end) == 4:
        return f"{start}～{end} 年"
    return f"{_date_text(start)}～{_date_text(end)}"


def reversed_range_message(start, end):
    """Ask whether the user meant start～end; both are checked dates."""
    return (
        f"要搜尋 {range_text(start, end)}嗎？請回覆「是」，或輸入另一段期間。"
    )


def literal_interval(text: str) -> tuple[str, str] | None:
    """(start, end) when text is entirely one date or one ordered range.

    Dates are Gregorian, as the calendar rules read them; anything else,
    including a reversed range, returns None.
    """
    try:
        text = checked_query(text)
        calendar = calendar_text(text)
    except ValueError:
        return None
    if calendar.reason:
        return None
    if calendar.literal and calendar.exact:
        return calendar.exact, calendar.exact
    text = english_month_text(text)[0]
    matches = _date_matches(text)
    if (
        len(matches) != 2
        or matches[0].start() != 0
        or matches[1].end() != len(text)
        or not _RANGE_LINK.fullmatch(
            text, matches[0].end(), matches[1].start()
        )
    ):
        return None
    first, second = matches
    try:
        start = _range_endpoint(text, first, second)
        end = _range_endpoint(text, second, first)
    except ValueError:
        return None
    return (start, end) if start and end else None


def ordered_range(query: str) -> RangeCorrection | None:
    """Return the corrected query and offered bounds, or None.

    Only text that calendar_text asks about is rewritten, never a lunar
    date. Endpoints become Gregorian dates, so a confirmed ROC range needs
    no second era question.
    """
    calendar = calendar_text(query)
    if calendar.reversed_range is None:
        return None
    query = calendar.query
    (low, high), start, end = calendar.reversed_range
    if _excluded_range(query[:low], query[high:]):
        return None
    first, last = (v + ("年" if len(v) == 4 else "") for v in (start, end))
    try:
        revised = checked_query(f"{query[:low]}{first}到{last}{query[high:]}")
    except ValueError:
        # Rewriting may lengthen text already at the query limit.
        return None
    return RangeCorrection(
        revised,
        (start, end),
        query[:low],
        query[high:],
        coverage_only=_period_edit_text(query) == query[low:high],
    )


_RANGE_CLAUSE_BREAK = re.compile(
    r"[,，、;；。!?！？]|\.(?=\s)|\bbut\b|但是?", re.I
)
_PARENTHETICAL = re.compile(r"\([^()]*\)|（[^（）]*）")
_RANGE_TAIL_JOIN = re.compile(
    r"[且並并和跟與与]|以及|同時|同时|\b(?:and|or|plus|also)\b", re.I
)
_RANGE_EXCLUSION_PREFIX = re.compile(
    r"\b(?:exclud(?:e|es|ing)|except|omit(?:ting)?|skip(?:ping)?|without|"
    r"(?:leave|leaving|filter|filtering|rule)\s+out|remove|drop|avoid|outside|"
    r"(?:do not|don['’]t|not)(?!\s+only\b))\b"
    r"|排除|剔除|略過|跳過|排掉|避開|不要(?!只)|"
    r"不(?:含|包括|包含|納入|收錄|列入|需要|用|必)|[無无毋][需須须]",
    re.I,
)
_RANGE_EXCLUSION_SUFFIX = re.compile(
    r"\b(?:excluded|omitted|skipped|(?:left|filtered)\s+out|"
    r"not\s+(?:be\s+)?(?:included|counted|needed|wanted|covered)|"
    r"(?:leave|keep)\s+(?:it|(?:that|this|the)\s+(?:period|range))\s+out)\b"
    r"|以外|之外|除外|(?:排除|剔除|略過|跳過|避開|不要(?!只)|"
    r"不(?:含|包括|包含|(?:用|必|需要)?(?:納入|收錄|列入|計入))"
    r"|(?:無須|無需)納入)\s*[吧呢]?\s*$",
    re.I,
)


def _range_clause_text(text):
    return _PARENTHETICAL.sub(
        lambda match: _RANGE_CLAUSE_BREAK.sub(" ", match[0]),
        without_titles(text),
    )


def _excluded_range(before, after):
    # Negation may govern the records or coverage named around the dates.
    # A separate clause can exclude a file format while keeping the dates.
    before = _RANGE_CLAUSE_BREAK.split(_range_clause_text(before))[-1]
    after = _RANGE_CLAUSE_BREAK.split(_range_clause_text(after), maxsplit=1)[0]
    before = re.split(
        r"\band\s+(?=(?:use|set|keep|include|limit|change|show|find|list)\b)",
        before,
        flags=re.I,
    )[-1]
    after = _RANGE_TAIL_JOIN.split(after, maxsplit=1)[0]
    return bool(
        _RANGE_EXCLUSION_PREFIX.search(before)
        or _RANGE_EXCLUSION_SUFFIX.search(after)
    )


def stated_range_parts(query):
    """Yield each literal civil range with the wording before and after it."""
    text, _ = english_month_text(query)
    masked = without_titles(text)
    for first, last in _linked_date_pairs(masked, _STATED_RANGE_LINK):
        before, after = text[: first.start()], text[last.end() :]
        connector = masked[first.end() : last.start()]
        if connector.strip().casefold() == "and" and not re.search(
            r"\bbetween\s*$", before, re.I
        ):
            continue
        yield before, after, _stated_range_bounds(masked, first, last)


_STATED_RANGE_LINK = re.compile(
    rf"{_RANGE_LINK.pattern}|\s+and\s+|\s*(?:往回到|回溯至)\s*", re.I
)


def _bare_range_year(match):
    text = match[0]
    return text if re.fullmatch(r"[12][0-9]{3}", text) else None


def _stated_range_bounds(text, first, last):
    try:
        low = _range_endpoint(text, first, last) or _bare_range_year(first)
        high = _range_endpoint(text, last, first) or _bare_range_year(last)
    except ValueError:
        return None
    return (low, high) if low and high else None


def _adjacent_date_modifier(query, match):
    prefix = query[: match.start()].rstrip(" ,;。!?、:()「」『』")
    prefix = _BEFORE_DATE_EDIT.sub("", prefix).strip()
    suffix = query[match.end() :].lstrip(" ,;。!?、:()「」『』")
    return (
        _DATE_PREFIX.search(prefix)
        or _DATE_SUFFIX.match(suffix)
        or _YEAR_PART.match(suffix)
        or _SHARED_YEAR_MONTH.match(suffix)
        or _start_word(query, match)
    )


def references_period(text):
    """Whether the clause refers to an identified period."""
    return bool(
        time_wording(text)
        or re.search(_PERIOD_REFERENCE, text)
        or re.search(
            r"[這这那該该此](?:個|个|段)?(?:[年月日季]|期[間间])", text
        )
    )


def modified_date_scope(query, matches):
    """Recognize temporal modifiers next to a date or in a scope clause."""
    scope = without_quantities(query)
    return bool(
        _NONEXCLUSIVE_PERIOD.search(scope)
        or _DETACHED_DATE_SCOPE.search(scope)
        or next(_range_pairs(query), None) is not None
        or any(
            _adjacent_date_modifier(scope, match)
            or _COMPACT_MONTH_RANGE.match(scope, match.end())
            for match in matches
        )
    )


def _exact_date_context(query, source, matches):
    if len(matches) != 1:
        return None
    match = matches[0]
    scope = without_quantities(query)
    prefix = scope[: match.start()]
    suffix = scope[match.end() :]
    qualifiers = (
        _ERA_QUALIFIERS
        if match["era"] in _JAPANESE_ERAS
        else _EXACT_TIME_QUALIFIERS
    )
    if qualifiers.search(prefix + " " + suffix) or modified_date_scope(
        query, matches
    ):
        return None
    return source[: match.start()].strip(), source[match.end() :].strip(
        " .!?。"
    )


def _civil_calendar(query, unquoted, normalized, dates, matches, notices):
    if len(matches) == 1 and any(
        _UNRESOLVED_ONE_YEAR.search(modifier[0])
        for modifier in _NONEXCLUSIVE_PERIOD.finditer(
            without_quantities(unquoted)
        )
    ):
        return CalendarText(
            query,
            "ambiguous_time",
            f"「{matches[0][0]}」應涵蓋哪一段期間？請提供起訖年份。",
        )
    context = _exact_date_context(unquoted, query, matches)
    return CalendarText(
        normalized,
        notices=tuple(notices[:4]),
        exact=dates[0] if context is not None else None,
        exact_context=context,
        literal=len(matches) == 1 and matches[0].span() == (0, len(unquoted)),
    )


_MONTH_NAMES = (
    "january february march april may june july august september "
    "october november december"
)
_ENGLISH_MONTHS = {name: n for n, name in enumerate(_MONTH_NAMES.split(), 1)}
_MONTH_WORD = r"(?<![a-z])(?:" + "|".join(_ENGLISH_MONTHS) + r")(?![a-z])"
_MONTH_YEAR = r"[0-9]{4}(?![0-9])"
_ENGLISH_MONTH_RANGE = re.compile(
    rf"(?P<first>{_MONTH_WORD})(?:\s+(?P<first_year>{_MONTH_YEAR}))?\s*"
    rf"(?:\b(?:through|to|until)\b|[-–—])\s*"
    rf"(?P<last>{_MONTH_WORD})(?:\s+(?P<last_year>{_MONTH_YEAR}))?"
    r"(?!\s+[0-9])",
    re.I,
)
_ENGLISH_MONTH_DATE = re.compile(
    rf"(?P<month>{_MONTH_WORD})\s+(?P<year>{_MONTH_YEAR})", re.I
)
_ENGLISH_DAY_DATE = re.compile(
    rf"(?<![\w/-])(?P<day>[0-9]{{1,2}})\s+"
    rf"(?P<month>{_MONTH_WORD})\s+(?P<year>{_MONTH_YEAR})",
    re.I,
)
_ENGLISH_YEAR_ENDPOINT = rf"(?<![\w/-]){_MONTH_YEAR}(?![\w/-])"
_ENGLISH_RANGE_CONNECTOR = r"\s+(?:through|to|until)\s+|\s*[–—]\s*"
_ENGLISH_MIXED_RANGE = re.compile(
    rf"(?P<first>{_MONTH_WORD}\s+{_ENGLISH_YEAR_ENDPOINT}|{_ENGLISH_YEAR_ENDPOINT})"
    rf"(?:{_ENGLISH_RANGE_CONNECTOR})"
    rf"(?P<last>{_ENGLISH_YEAR_ENDPOINT}|{_MONTH_WORD}\s+{_ENGLISH_YEAR_ENDPOINT})",
    re.I,
)
_ENGLISH_DATE_QUOTES = re.compile(
    r"""「[^」]*」|『[^』]*』|“[^”]*”|"[^"]*"|‘[^’]*’|(?<!\w)'[^']*'(?!\w)"""
)
_OPEN_ENGLISH_MONTH = re.compile(
    r"\b(?:not|except|excluding|before|after|since|until|earlier|later|"
    r"updated|published|clear|remove)\b",
    re.I,
)


def _english_month_value(month, year):
    return f"{year}-{_ENGLISH_MONTHS[month.lower()]:02d}"


def _english_mixed_endpoint(text):
    parts = text.split()
    return _english_month_value(*parts) if len(parts) == 2 else f"{text}年"


@_memoize_for_turn
def english_month_text(query: str) -> tuple[str, tuple[str, str] | None]:
    """Give explicit English dates the same tokens as numeric dates."""
    unquoted = _ENGLISH_DATE_QUOTES.sub(
        lambda match: " " * len(match[0]), without_titles(query)
    )
    if days := list(_ENGLISH_DAY_DATE.finditer(unquoted)):
        for match in reversed(days):
            month = _english_month_value(match["month"], match["year"])
            literal = f"{month}-{int(match['day']):02d}"
            query = query[: match.start()] + literal + query[match.end() :]
        return english_month_text(query)
    edits, ranges = [], []
    for match in _ENGLISH_MONTH_RANGE.finditer(unquoted):
        first = match["first_year"] or match["last_year"]
        last = match["last_year"] or first
        if first:
            low = _english_month_value(match["first"], first)
            high = _english_month_value(match["last"], last)
            edits.append((*match.span(), f"{low} 到 {high}"))
            ranges.append((low, high))
    edits.extend(_english_mixed_edits(unquoted))
    for match in _ENGLISH_MONTH_DATE.finditer(unquoted):
        if not any(start <= match.start() < end for start, end, _ in edits):
            edits.append(
                (*match.span(), _english_month_value(*match.groups()))
            )
    for start, end, value in sorted(edits, reverse=True):
        query = query[:start] + value + query[end:]
    if (
        len(ranges) == 1
        and len(edits) == 1
        and not _OPEN_ENGLISH_MONTH.search(unquoted)
    ):
        return query, ranges[0]
    return query, None


def _english_mixed_edits(text):
    open_period = _OPEN_ENGLISH_MONTH.search(text)
    for match in _ENGLISH_MIXED_RANGE.finditer(text):
        first, last = match.groups()
        low, high = map(_english_mixed_endpoint, (first, last))
        mixed = first.isdigit() != last.isdigit()
        before, after = text[: match.start()], text[match.end() :]
        if (
            low[:4] > high[:4]
            and _RANGE_EXCLUSION_PREFIX.search(after)
            and not _excluded_range(before, after)
        ):
            low, high = (v + "年" if len(v) == 4 else v for v in (low, high))
            yield (*match.span(), f"{low} 到 {high}")
        elif mixed and not open_period:
            yield (*match.span(), f"{low} 到 {high}")
        elif (
            (mixed or first.isdigit())
            and low[:4] > high[:4]
            and _excluded_range(before, after)
        ):
            yield (*match.span(), f"{low} 到 {high}")


_PERIOD_EDIT_NAME = r"(?:coverage|(?:date\s+|time\s+)?range|period)"
_PERIOD_EDIT_PREFIX = re.compile(
    r"^(?:(?:please\s+)?(?:change|switch|set|limit)\s+"
    rf"(?:(?:it|(?:the\s+)?{_PERIOD_EDIT_NAME})"
    r"\s+)?to\s+)?"
    rf"(?:(?:the\s+)?{_PERIOD_EDIT_NAME}\s+)?"
    r"(?:(?:從|从)\s*|from\s+)?"
    r"(?:(?:(?:期間|期间|時間|时间|日期)\s*)?限(?:定|於|于)?\s*)?"
    r"(?:(?:同一?年|[該该那]一?年)\s*)?",
    re.I,
)
_PERIOD_EDIT_SUFFIX = re.compile(
    r"\s*(?:的?\s*[資资]料(?:集)?|\b(?:data|datasets?))$", re.I
)


def _period_edit_text(query):
    text = _PERIOD_EDIT_PREFIX.sub("", date_edit_text(query), count=1)
    return _PERIOD_EDIT_SUFFIX.sub("", text).strip()


def closed_date_range(query):
    """Read an entire two-endpoint coverage edit, without a search topic."""
    interval = literal_interval(_period_edit_text(query))
    return interval if interval and interval[0] != interval[1] else None


_MONTH_EDIT_RANGE = re.compile(
    rf"(?P<first>{_NUMBER})\s*月(?:份)?{_SHARED_YEAR_MONTH.pattern}"
)
_COMPACT_MONTH_RANGE = re.compile(
    rf"\s*(?P<first>{_NUMBER}){_SHARED_YEAR_MONTH.pattern}"
)
_SEASON_AFTER_YEAR = re.compile(
    rf"\s*([春夏秋])(?:季|天)(?!{_RANGE_LINK.pattern})"
)
_SEASONS = {
    "春": (3, 5),
    "spring": (3, 5),
    "夏": (6, 8),
    "summer": (6, 8),
    "秋": (9, 11),
    "autumn": (9, 11),
    "fall": (9, 11),
    "冬": (12, 2),
    "winter": (12, 2),
}
_SEASON = re.compile(
    r"([春夏秋冬])(?:天|季)?|(spring|summer|autumn|fall|winter)", re.I
)
_SEASON_LINK = re.compile(
    rf"{_RANGE_LINK.pattern}|\s*\b(?:to|through|until)\b\s*", re.I
)


def _season_months(text):
    if season := _SEASON.fullmatch(text):
        return _SEASONS[(season[1] or season[2]).lower()]
    part = _YEAR_PART.fullmatch(text)
    if part and not part["half"]:
        first = 3 * number(part["quarter"] or part["quarter_code"]) - 2
        return first, first + 2
    return None


def _season_edit(text, year):
    if (match := _DATE.match(text)) and (
        match["year"] or not _dated_iso(match)
    ):
        years = stated_years(text)
        if len(years) == 1:
            year = f"{years[0][1]:04d}"
            text = text[match.end() :].strip()
    parts = _SEASON_LINK.split(text)
    if len(parts) != 2:
        return None
    start, end = map(_season_months, parts)
    if start is None or end is None:
        return None
    first, last = start[0], end[1]
    if first > start[1] or end[0] > last:
        return ()
    return _month_edit_bounds(year, first, last)


def _month_edit_bounds(year, first, last):
    if year and 1 <= first <= last <= 12:
        return f"{year}-{first:02d}", f"{year}-{last:02d}"
    return ()


def closed_range_edit(
    query: str, year: str | None
) -> tuple[str, str] | tuple[()] | None:
    """Resolve a complete month/season edit, or return () if it needs dates."""
    text = _period_edit_text(query)
    english, explicit = english_month_text(text)
    if explicit and literal_interval(english):
        return explicit
    if interval := literal_interval(text):
        if (
            all(len(value) == 7 for value in interval)
            and interval[0] != interval[1]
        ):
            return interval
    if ranges := stated_month_ranges(text):
        first = _DATE.match(text)
        if (
            len(ranges) == 1
            and first
            and (
                _SHARED_YEAR_MONTH.fullmatch(text, first.end())
                or _COMPACT_MONTH_RANGE.fullmatch(text, first.end())
            )
        ):
            start, end = ranges.pop()
            return (
                date.fromordinal(start).isoformat()[:7],
                date.fromordinal(end).isoformat()[:7],
            )
    if match := _MONTH_EDIT_RANGE.fullmatch(text):
        if not match["day"]:
            return _month_edit_bounds(
                year, number(match["first"]), number(match["month"])
            )
    if match := _ENGLISH_MONTH_RANGE.fullmatch(text):
        if not (match["first_year"] or match["last_year"]):
            return _month_edit_bounds(
                year,
                _ENGLISH_MONTHS[match["first"].lower()],
                _ENGLISH_MONTHS[match["last"].lower()],
            )
    return _season_edit(text, year)


def lunar_date_text(query):
    """Read literal lunar wording without converting it to a civil date."""
    spans = BOOK_TITLE.split(query)
    for pattern in (_LUNAR_RANGE, _LUNAR_SPAN, _LUNAR_DATE):
        for span in spans:
            if match := pattern.search(span):
                return match[0]
    return None


def calendar_text(query, *, series_era=None, coverage_years=None):
    query, english_range = english_month_text(checked_query(query))
    unquoted = without_titles(query)
    # A calendar name may be the subject. Never block it or apply Gregorian
    # arithmetic to its numbers; the planner separates topic from literal time.
    lunar_mentioned = bool(re.search(_LUNAR, unquoted, re.IGNORECASE))
    if lunar_mentioned and (
        _LUNAR_DATE.search(unquoted) or _LUNAR_RANGE.search(unquoted)
    ):
        return CalendarText(query, lunar_date=True)
    if _MALFORMED_ERA_YEAR.search(unquoted):
        return CalendarText(query, "invalid_date", _INVALID_ERA_DATE)
    if _MALFORMED_CIVIL_YEAR.search(unquoted):
        return CalendarText(query, "invalid_date", _INVALID_CIVIL_DATE)
    # Before era checks, so 民國114年至109年 is one ROC range, not a
    # question about 109年.
    reversed_range = _reversed_range(unquoted)
    if reversed_range is not None:
        message = reversed_range_message(
            reversed_range.start, reversed_range.end
        )
        return CalendarText(
            query, "reversed_time", message, reversed_range=reversed_range
        )
    inferred, clarification = _resolve_short_years(
        unquoted, series_era, coverage_years
    )
    if clarification is not None:
        return CalendarText(query, clarification.reason, clarification.message)
    matches = _civil_matches(unquoted, inferred)
    try:
        normalized, dates, notices = _normalize_civil_matches(
            query, matches, inferred
        )
    except InvalidEraDate:
        return CalendarText(query, "invalid_date", _INVALID_ERA_DATE)
    except ValueError:
        return CalendarText(query, "invalid_date", _INVALID_CIVIL_DATE)
    # Preserve the original offsets for separating the subject from the date.
    parsed = _civil_calendar(
        query,
        unquoted,
        query if lunar_mentioned else normalized,
        dates,
        matches,
        notices,
    )
    return replace(parsed, english_range=english_range)


def corrected_range_notice(start, end):
    return coded(
        "range_corrected",
        f"已改為 {range_text(start, end)}。",
        start=start,
        end=end,
    )


def _inferred_calendar_notice(notice: str) -> str:
    text = notice.split("；", 1)[0] + "。"
    if isinstance(notice, NoticeText) and notice.items:
        params = notice.items[0].get("params", {})
        return coded(
            "calendar_converted", text, **{**params, "inferred": True}
        )
    return text


def search_calendar(query, coverage_years):
    """Resolve the safe readings of a search period and describe any change."""
    calendar = calendar_text(query)
    if not calendar.lunar_date:
        for before, after, bounds in stated_range_parts(calendar.query):
            if bounds and _excluded_range(before, after):
                return replace(
                    calendar,
                    reason=calendar.reason or "ambiguous_time",
                    excluded_range=tuple(sorted(bounds, key=date_bounds)),
                )
    if calendar.reason == "reversed_time" and (
        ordered := ordered_range(query)
    ):
        return replace(
            calendar_text(ordered.query),
            condition_text=ordered.query,
            assumed_range=ordered.bounds,
            range_correction=ordered,
            notices=(corrected_range_notice(*ordered.bounds),),
        )
    if calendar.reason == "ambiguous_era":
        inferred = calendar_text(query, coverage_years=coverage_years)
        if not inferred.reason:
            interval = date_operand(inferred.query, inferred.query)
            return replace(
                inferred,
                assumed_range=(interval.start, interval.end)
                if interval
                else None,
                notices=tuple(
                    _inferred_calendar_notice(notice)
                    for notice in inferred.notices
                ),
            )
    return calendar


def uncertain_date_text(query):
    """Name the temporal operand, without including a separate search topic."""
    matches = _date_matches(without_titles(query))
    years = dict.fromkeys(
        f"{match[0]} 年" if re.fullmatch(r"[0-9]{4}", match[0]) else match[0]
        for match in matches
    )
    return "、".join(years) or date_edit_text(query)


def corrected_pending(pending, latest):
    """Replace one superseded date in a planner-only copy of pending text.

    Only an entire date reply can resolve this narrow adapter. Keep all
    subject, format and instruction text; do not erase other constraints or
    convert lunar dates ourselves. Complex/unrecognized corrections stay with
    the planner. The session's pending/state are not mutated before a
    successful search.
    """
    if not pending or not latest.literal or not latest.exact:
        return pending
    old = calendar_text(pending)
    if not old.reason and not old.lunar_date:
        return pending
    pattern = _LUNAR_SPAN if old.lunar_date else _DATE
    matches = list(pattern.finditer(old.query))
    if len(matches) != 1:
        return pending
    match = matches[0]
    remainder = old.query[: match.start()] + old.query[match.end() :]
    # Never collapse a range/exclusion or consume an incomplete lunar date.
    if (
        _COMPLEX_TIME.search(remainder)
        or _DATE.search(remainder)
        or re.match(rf"\s*(?:{_NUMBER}|初|廿|閏|闰)", old.query[match.end() :])
    ):
        return pending
    replacement = latest.exact + ("年" if len(latest.exact) == 4 else "")
    revised = (
        old.query[: match.start()] + replacement + old.query[match.end() :]
    )
    try:
        parsed = calendar_text(revised)
    except ValueError:
        return pending
    return (
        revised
        if not parsed.reason and parsed.exact == latest.exact
        else pending
    )


def without_quoted_titles(text):
    """Mask quoted material without shifting the surrounding text."""
    return QUOTED_TITLE.sub(lambda quote: " " * len(quote[0]), text)


_CATALOG_DATE_ROLE = re.compile(
    r"更新|發布|发布|上架|建立|出版|"
    r"\b(?:published|released|updated|modified|created|publication)\b",
    re.IGNORECASE,
)
_DATE_CLAUSE = re.compile(r"[,;。!?！？；，]")


def stated_coverage_dates(query):
    text = without_quoted_titles(query)
    for match, bounds in stated_date_literals(text):
        prefix = _DATE_CLAUSE.split(text[: match.start()])[-1]
        suffix = _DATE_CLAUSE.split(text[match.end() :], maxsplit=1)[0]
        if not _CATALOG_DATE_ROLE.search(prefix + " " + suffix):
            yield match, bounds


def date_operand(query, evidence):
    """Read a quoted civil operand in its original context."""
    # Keep calendar normalization importable by the standalone evaluator.
    from ..shared.dates import Interval

    query = without_quoted_titles(query)
    if not query.strip():
        return None
    calendar = calendar_text(query)
    if calendar.reason or calendar.lunar_date:
        return None
    # Parse the containing turn first. A quotation of the numeric part of an
    # identifier never creates a new match by introducing word boundaries.
    text = without_titles(english_month_text(query)[0])
    literal = english_month_text(evidence)[0]
    start = text.find(literal)
    if start < 0:
        return None
    matches = list(stated_coverage_dates(text))
    selected = [
        (match, bounds)
        for match, bounds in matches
        if start <= match.start() and match.end() <= start + len(literal)
    ]
    if len(matches) == len(selected) == 1:
        match, (low, high) = selected[0]
        if modified_date_scope(text, [match]):
            return None
        year = _civil_year(text, match)
        if year is None:
            return None
        value = _civil_value(match, year)
        operand = Interval(start=value, end=value)
        if operand.compile() == (low, high):
            return operand
    if selected and (bounds := calendar.english_range or calendar.edit_range):
        return Interval(start=bounds[0], end=bounds[1])
    return None


def covering_range(time, added):
    """The one range covering the current interval and an added period.

    An open end of the current interval stays open.
    """
    start, end = time.start, time.end
    if start is not None and date_bounds(added[0])[0] < date_bounds(start)[0]:
        start = added[0]
    if end is not None and date_bounds(added[1])[1] > date_bounds(end)[1]:
        end = added[1]
    return start, end


def period_touches(time, added):
    """Include overlap and adjacency at the dates' stated precision."""
    low, high = date_bounds(added[0])[0], date_bounds(added[1])[1]
    return (time.end is None or low <= date_bounds(time.end)[1] + 1) and (
        time.start is None or high >= date_bounds(time.start)[0] - 1
    )

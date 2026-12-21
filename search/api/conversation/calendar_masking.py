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
DATE_CLAUSE = re.compile(r"[,;、。!?！？；，]|\.(?=\s|$)")


_DATED_TITLE = re.compile(
    r"^\s*(?:年\s*)?(?:[\u3400-\u9fff]{0,8}(?:普[查査]|"
    r"[統统][計计][報报]告|年度[報报]告)|"
    r"(?:[a-z]+\s+){0,3}(?:census|annual report|survey report)\b)",
    re.I,
)
_COVERAGE_DATE = re.compile(
    r"涵[蓋盖]|覆[蓋盖]|[時时]間[範范][圍围]|\b(?:coverage|covering)\b", re.I
)


def catalog_date_clause(before, after):
    """Recognize a catalog date role anywhere in the date's own clause."""
    prefix = DATE_CLAUSE.split(before)[-1]
    suffix = DATE_CLAUSE.split(after, maxsplit=1)[0]
    clause = f"{prefix} {suffix}"
    return bool(
        _CATALOG_DATE_ROLE.search(clause)
        or _DATED_TITLE.match(suffix)
        and not _COVERAGE_DATE.search(clause)
    )


def date_is_title(query):
    """Check for an unquoted census or report title beginning with a year."""
    dates = tuple(re.finditer(r"(?<![0-9])[12]\d{3}(?![0-9])", query))
    return bool(dates) and all(
        _DATED_TITLE.match(query[match.end() :])
        and not _COVERAGE_DATE.search(query)
        for match in dates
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


def without_quoted_titles(text):
    """Mask quoted material without shifting the surrounding text."""
    return QUOTED_TITLE.sub(lambda quote: " " * len(quote[0]), text)

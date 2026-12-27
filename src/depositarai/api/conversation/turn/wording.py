"""Recognize condition wording that the other readers do not cover."""

import re
from collections.abc import Iterable, Iterator, Sequence
from typing import Literal, NamedTuple

from depositarai.api.conversation import cues
from depositarai.api.conversation.cues import _LATEST
from depositarai.api.conversation.dates.calendar_cache import _memoize_for_turn
from depositarai.api.conversation.dates.calendar_masking import (
    DATE_CLAUSE,
    without_titles,
)
from depositarai.api.conversation.dates.calendar_ranges import (
    _CONTRAST,
    _MONTH_WORD,
    _RANGE_CLAUSE_BREAK,
    _RANGE_EXCLUSION_PREFIX,
    _RANGE_EXCLUSION_SUFFIX,
)
from depositarai.api.conversation.dates.civil_dates import (
    _RANGE_LINK,
    YEAR_PART,
    _resolve_short_years,
    stated_years,
)
from depositarai.api.conversation.dates.time import _E, _N, _PERIODS
from depositarai.api.conversation.format_wording import (
    _ARCHIVE_FORMAT,
    _EXTENSION_WORD,
    _FORMAT_SCOPE,
    _KEEP_FILE_GROUP,
    _PREVIOUS_GROUP,
    _TIME_SCOPE,
    FORMAT_WORD,
    _mask_spans,
    omitted_file_formats,
)
from depositarai.api.conversation.places.matching import _ADJACENT
from depositarai.api.conversation.wire.file_edits import (
    FORMAT_WORDS,
    REPLACEMENT,
    format_word_values,
)
from depositarai.catalog.choices import CHOICES, CatalogField
from depositarai.catalog.names import language_names, one_of, read_names
from depositarai.catalog.policy import INFERRED_LANGUAGES

from .operands import Operand

_MONTH_NUMBER = r"(?:1[0-2]|[1-9]|十[一二]?|[一二三四五六七八九])"
THAT_YEAR = r"(?:同一?|那一?|[該该當当])年度?\s*的?\s*"
OF_THAT_YEAR = r"\s+of\s+(?:that|the(?:\s+same)?)\s+year\b"
# A part of a year that takes its year from the search in force.
YEARLESS = re.compile(
    rf"(?:{THAT_YEAR}|(?<![\d年]))"
    rf"(?:(?P<first_month>{_MONTH_NUMBER})\s*(?P<link>[到至~～-])\s*)?"
    rf"{_MONTH_NUMBER}\s*月"
    rf"|(?:{THAT_YEAR})?{YEAR_PART.pattern}(?:{OF_THAT_YEAR})?"
    rf"|(?!may\s+(?!to\b|through\b|until\b|of\b)\w){_MONTH_WORD}(?:{OF_THAT_YEAR})?"
    rf"|(?:the\s+)?(?P<english_half>first|second)\s+half{OF_THAT_YEAR}",
    re.I,
)
_WITHIN = r"\s*(?:以?[內内]|[間间]?以?[來来])"
_YEAR_NAMES = (
    "|".join(map(re.escape, _PERIODS["year_part"])).replace(r"\ ", r"\s+")
    or "(?!)"
)
_NAMED_YEAR = rf"(?:{_YEAR_NAMES}|(?:1[6-9]|20)\d\d)"
_PAST = (
    r"\b(?:past|last|previous|preceding|prior|trailing|within)\s+(?:the\s+)?"
)
_ROC_YEAR = re.compile(r"(?<![\d國国])(?<![國国]\s)1\d\d(?!\d)")
_ROC_RANGE_START = re.compile(
    rf"{_ROC_YEAR.pattern}(?:{_RANGE_LINK.pattern})$", re.I
)
# Each wording has a plain form that the shared readers know.
_PLAIN_FORMS = tuple(
    (re.compile(pattern, re.I), form)
    for pattern, form in (
        (
            # 民國110年內 and 2015年內 name a year, not a duration.
            rf"(?<![近去第每數数幾几多國国\d])(?<![國国]\s)(?P<this>[這这]\s*)?"
            rf"(?!\d{{3}})(?P<number>{_N})\s*(?:[個个]\s*)?"
            rf"(?P<unit>[年月週周天])(?(this)(?:{_WITHIN})?|{_WITHIN})",
            r"近\g<number>\g<unit>",
        ),
        (rf"{_PAST}(?P<n>{_E})\s+yrs?\b", r"past \g<n> years"),
        (r"\ba\s+year\s+ago\b", "1 year ago"),
        (r"\b(?:the\s+)?year\s+before\s+last\b", "2 years ago"),
        (r"\bcurrent\s+year\b", "this year"),
        *(
            (
                rf"\b(?:the\s+)?{re.escape(ordinal)}\s+quarter\s+of\s+"
                rf"(?P<year>{_NAMED_YEAR})\b",
                rf"\g<year>年第{index}季",
            )
            for ordinal, index in cues._ORDINALS.items()
            if index <= 4
        ),
        *(
            (
                rf"\b(?:the\s+)?{re.escape(ordinal)}\s+half\s+of\s+"
                rf"(?P<year>{_NAMED_YEAR})\b",
                rf"\g<year>年{'上下'[index - 1]}半年",
            )
            for ordinal, index in cues._ORDINALS.items()
            if index <= 2
        ),
        (
            rf"{_PAST}(?P<n>{_E})\s+(?P<unit>year|month|week|day)s?\b",
            r"past \g<n> \g<unit>s",
        ),
        (r"\bpast\s+(?P<unit>year|month)\b", r"past 1 \g<unit>"),
        (r"\b(?:past|last)\s+decade\b", "past 10 years"),
        ("大前年", "三年前"),
        # 那2016年呢 opens with a particle; 那3年 is a duration.
        (r"(?<!\w)那(?:[麼么])?(?=\s*[0-9]{3,4}\s*[年/-])", ","),
        # After a written day, the week before it needs no clock.
        (r"(?<![\d日號号])(?<![\d日號号]\s)前\s*[一1]\s*[週周]", "上週"),
        (rf"(?<=[年度前])[\s的(]+(?={YEARLESS.pattern})", " "),
        (
            rf"\b(?P<year>{_NAMED_YEAR})\s+in\s+(?P<month>{_MONTH_WORD})",
            r"\g<month> \g<year>",
        ),
        (
            rf"(?P<month>{_MONTH_WORD})\s+of\s+(?={_NAMED_YEAR}\b)",
            r"\g<month> ",
        ),
        (
            r"(?P<last>\d(?:\s*[年月日號号])?)\s*"
            r"(?:[至迄]今(?![天年月週周])|[到至]\s*(?:[現现]在|目前)"
            r"|\b(?:to|until|till|through)\s+(?:now|(?:the\s+)?present)\b"
            r"|\bto\s+date\b(?!\s+of\b))",
            r"\g<last>到今天",
        ),
        (
            r"(?<!\d)(?P<ten>[12]\d\d)0(?:\s*年代|s\b)"
            r"(?!\s*(?:[到至~–-]|(?:to|through|until)\b))",
            r"\g<ten>0年到\g<ten>9年",
        ),
        # The calendar reads 為 2015 and 為2015年 as a year, but not 為2015.
        (r"(?<=[是為为])[12]\d{3}(?!\s*[\d年/.-])", r"\g<0>年"),
        (
            # Reserve YYYY-01 through YYYY-31 for months, even invalid ones.
            rf"(?<![\w-])(?P<first>(?P<century>(?P<old>1[6-9])|20)\d\d(?:\s*年)?"
            rf"(?:{_RANGE_LINK.pattern}))(?!(?<=-)(?:[0-2]\d|3[01])"
            r"(?!\s*(?:年|[學学]年度)))"
            r"(?P<last>(?(old)[3-9]|\d)\d)"
            r"(?=\s*(?:年|[學学]年度)|(?<=1[3-9]|[2-9]\d)(?![a-z\d%-]|\s*[月個个]))",
            r"\g<first>\g<century>\g<last>",
        ),
    )
)
# Pointing words, an amount and a unit make a period, in any combination.
_HAN = (
    r"(?:\d{1,2}(?!\d)"
    r"|[〇零一二三四五六七八九十百兩两幾几數数多好半餘余]{1,5})"
)
_UNIT = (
    r"(?:年代|[學学]?年度?|[學学]?期(?![間间刊末望限待貨货])|季度?|月|[週周]"
    r"|世[紀纪])"
)
_EN_UNIT = (
    r"(?:years?|yrs?|quarters?|months?|weeks?|decades?|centur(?:y|ies)"
    r"|spring|summer|autumn|winter)\b"
)
_EN_AMOUNT = (
    rf"(?:(?:{_E}|an?|the|few|several|couple|of|half|dozen|calendar"
    r"|fiscal|[a-z]+teen|[a-z]+ty|eleven|twelve)[\s-]+)"
)
# Consume even an unfinished run so no suffix starts a second scan.
_PERIOD = re.compile(
    r"(?:(?:最近|[過过]去|大前|(?<![提以之])前|[上下後后這这那本當当隔同去今明近]"
    rf"|(?<![這这那本每上下第一\d])次)(?:\s*+的)?\s*+)++(?P<unit>(?:{_HAN}\s*"
    rf"(?:[至到~-]\s*{_HAN}\s*)?)?(?:[個个]\s*)?{_UNIT}(?![齡龄級级輕轻])[初底來来]?)?"
    rf"|(?P<plain>(?<![\d第])(?:\d{{3,4}}|{_HAN})\s*(?:[個个]\s*)?"
    rf"(?:年代|世[紀纪]|{_UNIT}\s*(?:多|[以之]?[內内來来前後后間间])+)"
    r"|(?<![\d年])年[初底]"
    r"|\b(?:past|last|previous|preceding|prior|trailing|recent|next|following"
    rf"|coming|this|current|within)[\s-]+{_EN_AMOUNT}{{0,4}}{_EN_UNIT}"
    rf"|\b{_EN_AMOUNT}{{1,4}}{_EN_UNIT}\s+(?:ago|back|before|earlier|later)\b"
    r"|\b\w+(?:st|nd|rd|th)[\s-]+centur(?:y|ies)\b|(?<!\w)['’]?\d{1,3}0s\b"
    r"|(?<!\w)['’]\d\d\b)",
    re.I | re.A,
)


def periods(text: str):
    for match in _PERIOD.finditer(text):
        if match["unit"] or match["plain"]:
            yield match


# 2020年前五年 is five years, not every year before 2020.
COUNT_FROM_DATE = re.compile(
    rf"\s*[以之]?[前後后]\s*(?:\d{{1,3}}|{_HAN})\s*(?:[個个]\s*)?[年月日天週周]"
)
# The shared readers take 兩三年 for 23 years.
APPROXIMATE = re.compile(
    r"[幾几數数多好餘余]|近[年月]|^recent\s+(?:years|months|weeks)|年代|世[紀纪]|\ds$|[至到~-](?!今|to\b|date)"
    r"|(?<![一二三四五六七八九〇零])[一二三四五六七八九兩两]{2}\s*[個个]?\s*[年月週周]"
)
_START = (
    r"(?P<start>起始|[開开]始|起[點点]|下限|"
    r"(?<![-\w])(?:start|beginning|lower)\b)"
)
_END = r"(?:[結结]束|[終终][止點点]|上限|(?<![-\w])(?:end|upper)\b)"
_BOUND_BEFORE = re.compile(
    rf"(?:{_START}|{_END})(?:\s|年份?|日期?|[時时][間间]|[的改挪移延定]|"
    r"[設设調调]整?|[成到至為为是在:=]|"
    r"\b(?:date|year|bound(?:ary)?|it|should|be|is|to|in|at|on|as)\b)*$",
    re.I,
)
_BOUND_AFTER = re.compile(
    rf"\s*年?\s*(?:[當当]作?|[作做]?[為为]|\bas\b)?\s*(?:the\s+)?(?:new\s+)?"
    rf"(?:{_START}|{_END})(?:\s*(?:date|year|日期?|年份?))?\s*"
    r"(?=$|[,;.。!?])",
    re.I,
)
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
# An open end such as 2012+ or ~2012, around the date itself.
OPEN_SYMBOL = re.compile(
    r"(?:[<>≤≥~～〜→]\s*|(?<!\w)[–—-])\0"
    r"|\0\s*年?\s*(?:[+~～〜→]|[–—-](?!\s+\w))(?!\s*\d)"
)
# Joins two dates such as 2015年底到2019年初.
RANGE_LINK = re.compile(r"\s*(?:年\s*)?[初中底末]\s*[到至]\s*")
# Leads from a date to an earlier one: 2018 往回看到 2012.
BACK_LINK = re.compile(
    r"\s*[^\d.;。；]{0,12}?(?:往[前回]|回[溯推]|倒推"
    r"|\bback(?:wards?)?\s+(?:to|through|until)\b)[^\d.;。；]{0,8}",
    re.I,
)
_EXCEL = (
    "|".join(
        re.escape(word)
        for word, values in FORMAT_WORDS["office"].items()
        if values == ("XLSX",)
    )
    or "(?!)"
)
_SHEETS = (
    "|".join(
        re.escape(word)
        for word in FORMAT_WORDS["spreadsheet"]
        if not word.isascii()
    )
    or "(?!)"
)
_PROGRAMS = read_names("program", {"notice"}, optional=True)["names"]
_PROGRAM = "|".join(map(re.escape, _PROGRAMS)).replace(r"\ ", r"\s+") or "(?!)"
_TOOL = re.compile(
    rf"(?<![a-z0-9.])(?:(?P<excel>{_EXCEL})"
    rf"(?:\s*的?\s*(?:{_SHEETS}))?|{_PROGRAM})(?![a-z0-9])",
    re.I,
)
# Names for several counties that match no catalog region.
_INFORMAL = read_names(
    "informal", {"notice"}, "names", "english", optional=True
)
_INFORMAL_EN = (
    "|".join(
        re.escape(name).replace(
            r"\ ", r"[-\s]+" if name.startswith("mid") else r"\s+"
        )
        for name in _INFORMAL["english"]
    )
    or "(?!)"
)
INFORMAL_REGION = re.compile(
    rf"{one_of(_INFORMAL['names'])}"
    r"(?!溪|大[圳橋桥學学]|[藥药縱纵])(?:地[區区]|平原|生活圈)?"
    rf"|\b(?:{_INFORMAL_EN})\b"
    r"|\b(?:north|south|east|west|central|mid)(?:ern)?[-\s]+"
    r"(?:region|area|part|side|coast|half|counties|cities)\b(?!\s+of\b)",
    re.I,
)


_CANCEL = r"取消|清除|移除|解除|去掉|拿掉"
_LIMIT = (
    r"(?:限制|[條条]件|[範范][圍围]|[篩筛][選选]|要求|"
    r"\b(?:limit(?:ation)?s?|restrictions?|filters?|conditions?|"
    r"requirements?|preferences?|range)\b)"
)
_WHOLE = (
    r"(?:全(?:[臺台][灣湾]?(?![語语])|[國国島岛])|\b(?:nation|island|country)-?wide\b"
    r"|\b(?:all|whole|entire|across|throughout)\s+(?:(?:of|over|the)\s+)*"
    r"(?:taiwan|country|island)\b)"
)
# 所有年份 lifts a limit by itself; 所有條件 needs 取消.
_ALL_OF = (
    rf"(?:所有|全部|\ball\b)(?=\s*(?:的\s*)?(?:{_TIME_SCOPE}|{_FORMAT_SCOPE}))"
)
_BOTH_SIDES = rf"不限制?|不拘|不[設设]限|[隨随][便意]|{_CANCEL}"
_LIFT_BEFORE = (
    rf"(?:{_BOTH_SIDES}|不[管論论分]|[無无][論论]|任[何意]|{_ALL_OF}|{_WHOLE}"
    rf"|(?:[沒没]有|不[要用需]要?(?!\s*(?:{_CANCEL})))"
    rf"(?=[^,;。]{{0,12}}{_LIMIT})"
    r"|\b(?:clear|remove|drop|lift|reset|any|whatever|whichever|anytime"
    r"|anywhere|no\s+particular|regardless\s+of|don['’]t\s+care)\b"
    rf"|\b(?:no|without)\b(?=[\w\s/-]{{0,30}}{_LIMIT}))"
)
_LIFT_AFTER = (
    rf"(?:都?\s*(?:{_BOTH_SIDES})|都(?:可以?|行|好)|皆可|[無无]所[謂谓]|[沒没]差|不重要|不[管論论]"
    rf"|不[要用需必]要?\s*{_LIMIT}"
    r"|\bdoes(?:n['’]t|\s+not)\s+matter\b)"
)
# An area noun belongs to the name before it: 宜蘭地區, 南部任何地區.
# Then 不限 may keep the region or lift it, but 都可以 keeps it.
_AFTER_NAME = re.compile(
    r"(?:\s*(?:任[何意])?(?:地[區区]|[區区]域|[縣县]?市|(?:area|region)s?\b))?\s*"
    rf"(?P<lift>(?!都[可行好]|皆){_LIFT_AFTER}(?!\w))?",
    re.I,
)
_EVERY = (
    rf"(?:(?:所有|全部|任何|一切|\b(?:all|any|every)\b)\s*+(?:的\s*+)?{_LIMIT}"
    r"|\beverything\b)"
)
# 限制都取消 lifts every limit, but 格式限制都取消 lifts only one.
_EACH = rf"(?:{_LIMIT}\s*(?:全部|全都|都)|\bno\s+{_LIMIT})"


def _phrase(text: str):
    """Match a text of the choices. In English it can be a plural."""
    words = r"[\s-]+".join(map(re.escape, re.split(r"[\s-]+", text)))
    if not text.isascii():
        return words
    return rf"(?<![a-z0-9_]){words}s?(?![a-z0-9_])"


LimitField = Literal[
    "time", "formats", "extensions", "place", CatalogField, "all"
]
_NAMES: dict[LimitField, str] = {
    **{
        choice.name: "|".join(map(_phrase, (*choice.aliases, *choice.label)))
        for choice in CHOICES
    },
    "time": rf"(?:{_TIME_SCOPE}|什[麼么][時时][候间間]|哪一?年"
    r"|\b(?:periods?|anytime)\b)",
    "formats": _FORMAT_SCOPE,
    "extensions": _EXTENSION_WORD,
    "place": rf"(?:{_WHOLE}|不限[範范][圍围]|(?<!\w)[範范][圍围](?=不限)"
    r"|地[區区點点方]|[區区]域|[縣县]市|哪[裡里兒儿]"
    r"|\b(?:areas?|regions?|locations?|places?|count(?:y|ies)|anywhere)\b)",
    "all": _EVERY,
}
_LINK = (
    r"(?:\s++|[的了也請请和跟與与及、]|什[麼么]|各[種种]|所有|全部|"
    r"\b(?:all|every|an?|the|and|or|please|on|about|by|is|are|fine|ok|okay|will"
    r"|do|works?)\b)"
)
_NAME = "|".join([*_NAMES.values(), _EACH])
_ITEM = rf"(?:{_NAME}|{_LIMIT}|{_LINK})"
# 任何 and 什麼 govern what follows: 中部地區任何年份 keeps the place.
_GOVERNS = rf"(?:什[麼么]|哪|任[何意]|{_ALL_OF}|\b(?:any|what|which))"
_GOVERNED = rf"\s*+{_ITEM}?(?:(?!{_GOVERNS}){_ITEM}\s*+)*+"
_COMMAND = rf"(?:{_LIFT_BEFORE}\s*+)++{_GOVERNED}{_LIFT_AFTER}*+"
_LIFT_RUN = re.compile(
    rf"{_COMMAND}"
    rf"(?!\d)(?=$|[^\w\s]|[^\x00-\x7f]|(?<=\s)(?:for|in|of|from|with|but|any)\b"
    rf"|(?<![\x00-\x7f]))"
    rf"|{_WHOLE}|(?P<open>{_COMMAND})"
    rf"|(?P<names>{_LINK}{{0,4}}(?:{_NAME}){_GOVERNED})"
    rf"(?P<after>{_LIFT_AFTER}++)?",
    re.I,
)
_EDGE = r"(?:\s|[的了和跟與与及、請请]|\b(?:the|and|or|please|on|is|are)\b)+"
_EDGES = re.compile(rf"^{_EDGE}|(?<!\s){_EDGE}$", re.I)
_REST = r"(?:其[他它餘余]|\b(?:else|other|rest)\b)"
_RETAIN = (
    r"(?:沿用|照[舊旧]|保留|維持|维持|不[變变]|原[樣样]|照之前"
    r"|(?:之前|先前|上次|前次|原[本先])[^,。;]{0,30}(?:一[樣样]|相同|一致))"
)
_KEEP = (
    rf"(?:{_RETAIN}|{_KEEP_FILE_GROUP}"
    r"|一[樣样]|相同|同一[個个]?)"
)
_AND = r"(?:以及|[並并]且?|而且?)"
_KEPT_RUN = re.compile(
    rf"(?>{_KEEP}|{_PREVIOUS_GROUP}|{_REST}|{_ITEM}|{_AND}|都|皆|就好){{1,24}}"
    rf"(?=\s*(?:$|[,;、。!?]|\.(?!\w)|{_AND})|(?<=\s)(?:but|for|with)\b)",
    re.I,
)
_CANCELS = re.compile(rf"{_CANCEL}|\b(?:clear|remove|drop|lift)\b", re.I)
# 不可以取消 keeps the limit, and 可不可以取消 asks to lift it.
_MODAL = "[想要能可以應应該该必需用會会有是再把將将]"
_NEGATED = re.compile(
    rf"(?P<asked>{_MODAL})[不沒没](?P=asked){_MODAL}*\s*$"
    rf"|(?P<not>[不別别勿未沒没]{_MODAL}{{0,3}}|\b(?:not|never|without)"
    r"(?:\s+be)?|n['’]t)\s*$",
    re.I,
)
_EVERY_LIMIT = re.compile(
    r"(?<!\w)(?:其[他它餘余])?(?:全?都|全部)不限制?(?!\w)"
)
_LIFTED_VALUE = re.compile(
    rf"(?:[請请]|please\b)?\s*(?:{_CANCEL}|\b(?:clear|remove|drop|lift)\b)"
    rf"(?:\s|的|\bthe\b)*+(?:{_TIME_SCOPE})?(?:\s|的)*+{_LIMIT}?\s*",
    re.I,
)

_ASKING = re.compile(
    r"(?:[請请]|[幫帮](?:我|忙)|我[想要]*|想|要|[尋寻]?找|[搜查][尋寻詢询]?)*"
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
# A bare name can set only an inferred language. A dataset phrase can
# also name an unsupported language, which reaches a notice.
LANGUAGES = language_names()
_LANGUAGE_NAMES = {
    word: values
    for names in LANGUAGES.values()
    for word, values in names.items()
}
_LANGUAGE_CODES = {
    code: re.compile(
        "|".join(
            re.escape(word)
            for word, values in _LANGUAGE_NAMES.items()
            if values == (code,)
        )
        or "(?!)",
        re.I,
    )
    for code in INFERRED_LANGUAGES
}
_PREFIX = "|".join(map(re.escape, LANGUAGES["prefix"])) or "(?!)"
_WRITING = "|".join(map(re.escape, LANGUAGES["writing"])) or "(?!)"
_LABEL = "|".join(map(re.escape, LANGUAGES["label"])) or "(?!)"
_HAN_LANGUAGES = (
    "|".join(
        re.escape(word)
        for word in _LANGUAGE_NAMES
        if not word.isascii() and word not in LANGUAGES["standalone"]
    )
    or "(?!)"
)
_EN_LANGUAGES = (
    "|".join(re.escape(word) for word in _LANGUAGE_NAMES if word.isascii())
    or "(?!)"
)
_LANGUAGE_CONDITION = re.compile(
    rf"({_HAN_LANGUAGES})(?:版本?)?的?\s*"
    r"(?:資料集|资料集|資料|资料|數據|数据)"
    rf"|(?:語言|语言)(?:是|為|为|要|限|限定)?\s*({_PREFIX}|{_WRITING}|{_LABEL})"
    rf"|(?:以|用)({_PREFIX}|{_WRITING})(?:撰寫|撰写|寫成|写成|書寫|描述|呈現)"
    rf"|\b({_EN_LANGUAGES})(?:-language)?\s+"
    r"(?:datasets?|data|metadata)\b"
    r"|\b(?:datasets?|data)\s+(?:written\s+)?in\s+"
    rf"({_EN_LANGUAGES})\b",
    re.IGNORECASE,
)
_DATASET_LANGUAGE_PREFIX = re.compile(
    r"^(?P<request>(?:請|请)?\s*(?:幫我|帮我)?\s*(?:我?想\s*)?"
    r"(?:查找|搜尋|搜索|找)\s*)?"
    rf"(?P<language>{_PREFIX})的\s*(?![或和及與与且、])(?=\S)"
    r"(?(request)|(?=[^,;。!?]*[資资]料))"
)
# 取消格式排除 lifts one half of a file limit, which no role can say.
_HALF = r"(?:排除|包含|\bexclu\w+|\binclu\w+|\brequired\b)"
# 清除格式「PDF」 lifts one value.
_PART_OF_LIMIT = re.compile(
    rf"\s*+(?:{_HALF}|(?:[「『“\"]\s*+)?(?:{FORMAT_WORD.pattern}))", re.I
)
_UNKNOWN_LIMIT = re.compile(
    rf"(?:{_CANCEL})[^\s,;。]{{1,12}}?{_LIMIT}"
    rf"|\b(?:clear|remove|drop|lift)\s+(?:\w+\s+){{1,3}}?{_LIMIT}"
    rf"|(?:{_CANCEL}|\b(?:clear|remove|drop|lift)\b)"
    r"(?=[^,;。]{0,24}(?:格式|副[檔档]名|\b(?:formats?|extensions?)\b))"
    rf"[^,;。]{{0,16}}?{_HALF}(?:\s*(?:的?格式|副[檔档]名|formats?|extensions?))?"
    rf"|(?:{_CANCEL})[^\s,;。a-z]{{0,6}}{_HALF}(?=\s*(?:$|[,;。!?]))"
    # 只保留實驗區東南角內的測點 names an area that no reader knows.
    r"|只(?:保留|要|看|限)[^\s,;。]{2,20}?[內内](?=的|\s*(?:$|[,;。!?]))",
    re.I,
)


def plain_forms(query: str):
    """Yield spans such as 五年內 with a form that the shared readers know."""
    # 民國九十九年 is a written year, not the end of 十九年內.
    years = [match.span() for match, _ in stated_years(query)]
    for pattern, form in _PLAIN_FORMS:
        for match in pattern.finditer(query):
            start, end = match.span()
            if "number" not in form or not any(
                start < last and first < end for first, last in years
            ):
                yield (start, end), match.expand(form)


def era_forms(query: str, years: Sequence[int]):
    """Yield each year such as 113年 that only the ROC calendar explains.

    With fewer than three digits, 30年 is more often a duration.
    """
    inferred, _ = _resolve_short_years(
        without_titles(query), (years[0], years[-1])
    )
    for start, _ in inferred:
        if _ROC_YEAR.match(query, start):
            if first := _ROC_RANGE_START.search(query[:start]):
                yield (first.start(), first.start() + 1), "民國1"
            yield (start, start + 1), "民國1"


def bound_noun(before: str, after: str):
    """Read which end of the period the wording names, if any."""
    if match := _BOUND_BEFORE.search(before) or _BOUND_AFTER.match(after):
        return "start" if match["start"] else "end"
    return None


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
_CLAUSE_START = rf"(?:^|{DATE_CLAUSE.pattern}|[但也而]|\b(?:but|and)\b)"
_SUBJECT_REFUSAL = re.compile(
    rf"{_CLAUSE_START}\s*(?P<phrase>"
    rf"(?:(?P<between>除了)|{cues._REJECT}|{cues._REJECT_EN})\s*"
    rf"(?P<x>(?:(?!{_CLAUSE_START}|{cues._REJECT})[^()的]|、){{1,40}})"
    rf"(?(between)(?:以外|之外)|(?=$|{_CLAUSE_START}|的|{cues._REJECT})))",
    re.I,
)


def subject_refusals(text: str):
    masked = cues._TITLE_OR_QUOTE.sub(lambda m: "(" * len(m[0]), text)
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
            _CONTRAST.match(tail) or is_connecting(match["x"].split()[0])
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
    lead = text[match.start() : start].strip()
    if _NEGATED.search(text[: match.start()]):
        return None
    if stop := _CONTRAST.search(text, start, end):
        if lead.casefold() == "not":
            return None
        end = stop.start()
    if text[start:end].rstrip().endswith("了"):
        return None
    if (join := _ADDED_BEFORE.search(text[start:end])) and _NO.match(
        text, end
    ):
        end = join.start() + start
    return start, end


def lifts_value(clause: str):
    """Whether the words around a value take that value away."""
    return bool(_LIFTED_VALUE.fullmatch(clause.strip(" .!?。")))


def tool_operands(query: str):
    """Read programs and file types that the shared reader leaves out."""
    for match in _TOOL.finditer(query):
        values = format_word_values(match["excel"]) if match["excel"] else ()
        yield Operand("formats", match.span(), match[0], values)
    for name in omitted_file_formats(query):
        named = re.search(re.escape(name), query, re.I)
        if match := named or _ARCHIVE_FORMAT.search(query):
            yield Operand("formats", match.span(), match[0], ())


def lifted_fields(
    query: str, places: Iterable[tuple[int, int]] = ()
) -> Iterator[tuple[tuple[int, int], LimitField]]:
    """Yield each span that lifts limits, with every field it names."""
    # The words of a named place lift nothing: 南部地區不限年份 is any year.
    for start, end in places:
        after = _AFTER_NAME.match(query, end)
        if after and after["lift"]:
            yield after.span("lift"), "place"
        end = after.end() if after else end
        query = query[:start] + "," * (end - start) + query[end:]
    for match in _EVERY_LIMIT.finditer(query):
        yield match.span(), "all"
    for run in _lift_runs(query):
        text = _EDGES.sub("", run[0])
        start = query.index(text, run.start())
        half = _PART_OF_LIMIT.match(query, run.end())
        if not half and not _negated(query[:start]):
            for field in _named_fields(text):
                yield (start, start + len(text)), field


def kept_fields(query: str) -> Iterator[tuple[tuple[int, int], LimitField]]:
    """Yield each span that keeps limits in force: 年份照舊, 其他不變."""
    for run in [*_KEPT_RUN.finditer(query), *_lift_runs(query)]:
        text = _EDGES.sub("", run[0])
        start = query.index(text, run.start())
        # 不取消格式限制 keeps a limit too.
        command = _CANCELS.search(text) or re.search(_KEEP, text, re.I)
        if not command or _negated(query[:start]) != bool(
            _CANCELS.search(text)
        ):
            continue
        # Without a name, the words must be a clause: 水質保留 keeps nothing.
        before = query[: run.start()].rstrip()
        named = _named_fields(text)
        if (
            named
            or re.search(rf"{_REST}|{_LIMIT}", text, re.I)
            or not before
            or DATE_CLAUSE.match(before[-1])
        ):
            for field in named or ["all"]:
                yield (start, start + len(text)), field


@_memoize_for_turn
def _lift_runs(query: str):
    # Consume names without a command once, even when nothing is lifted.
    return tuple(
        run
        for run in _LIFT_RUN.finditer(query)
        if not run["open"] and (not run["names"] or run["after"])
    )


def _negated(before: str):
    match = _NEGATED.search(before)
    return bool(match and match["not"])


def _named_fields(text: str) -> list[LimitField]:
    """Name each limit in a run; "no limits" alone names every one."""
    named: list[LimitField] = [
        field
        for field, scope in _NAMES.items()
        if re.search(scope, text, re.I)
    ]
    if not named and re.search(_EACH, text, re.I):
        named.append("all")
    return named


def _standalone_language(query: str):
    """Read "English only" but leave requests about the reply alone."""
    for code, name in _LANGUAGE_CODES.items():
        if not (match := name.search(query)):
            continue
        before, after = query[: match.start()], query[match.end() :]
        if re.search(r"用\s*$", before):
            continue
        if re.search(r"\bin\s*$", before, re.I) and not re.search(
            r"\bonly\b", query, re.I
        ):
            continue
        if is_connecting(before) and is_connecting(after):
            yield match.span(), (code,)


def is_language_name(text: str):
    return any(name.fullmatch(text) for name in _LANGUAGE_CODES.values())


def language_values(query: str, conditions: Iterable[tuple[int, int]]):
    """Yield each dataset language with the code that the catalog uses."""
    prefix = _DATASET_LANGUAGE_PREFIX.match(query)
    spans = [match.span() for match in _LANGUAGE_CONDITION.finditer(query)]
    if prefix and not _LANGUAGE_CONDITION.match(
        query, prefix.start("language")
    ):
        spans.insert(0, prefix.span("language"))
    if not spans:
        yield from _standalone_language(_mask_spans(query, conditions))
        return
    for start, end in spans:
        codes = tuple(
            code
            for code, name in _LANGUAGE_CODES.items()
            if name.search(query, start, end)
        )
        yield (start, end), codes


_CHOICE_WORDS: list[tuple[str, CatalogField, tuple[str, ...]]] = [
    (word, choice.name, values)
    for choice in CHOICES
    for word, values in choice.words.items()
]
# The longest one wins, so CC BY-NC-SA is not CC BY.
_CHOICE_WORDS.sort(key=lambda item: -len(item[0]))
_CHOICE_WORD = re.compile(
    "|".join(f"({_phrase(word)})" for word, *_ in _CHOICE_WORDS) or "(?!)",
    re.I,
)


# In "5 cc by mouth", cc is a unit. In "2019 CC BY photos", it is not.
_CUBIC = re.compile(r"(?<=\d)\s*(?:cc|CC)\s+by\b(?!-|\s+\d\.\d)")


def choice_words(query: str):
    """Yield each phrase that names values of a choice."""
    query = _CUBIC.sub(lambda match: " " * len(match[0]), query)
    for match in _CHOICE_WORD.finditer(query):
        for found, (_, name, values) in zip(match.groups(), _CHOICE_WORDS):
            if found:
                yield match.span(), name, values


def names_choice(text: str, name: CatalogField):
    """Whether a text names this choice, as in 授權, or one of its values."""
    return bool(re.search(_NAMES[name], text, re.I)) or any(
        found == name for _, found, _ in choice_words(text)
    )


def latest_words(query: str):
    """Find the words that ask for the newest data first."""
    return (match.span() for match in _LATEST.finditer(query))


# Near something that is no place name: 安平周邊, around that site's area.
NEAR_OTHER = re.compile(
    rf"(?<=\w)(?:{_ADJACENT})|\b(?:near|around)\s+(?=(?:the|that|this)\b)"
    rf"\w+(?P<other>(?:\s+(?!(?:{_CONNECTING.pattern})(?!['’]))[\w'’-]+)+)",
    re.I,
)


_ONLY_CONNECTING = re.compile(rf"(?:{_CONNECTING.pattern})*+", re.I)


def is_connecting(text: str):
    """Whether the text names no subject, as in 那…呢 or "only …, please"."""
    return bool(_ONLY_CONNECTING.fullmatch(text))


def without_edits(text: str):
    """Return the words that neither change nor connect a condition."""
    return _CONNECTING.sub("", _EDIT.sub(" ", text))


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
# Beside these words, 不 does not reject the value itself: 有沒有 PDF,
# 其他不要, 不是只要 PDF.
_NO_REFUSAL = re.compile(
    r"(\w)[不沒没]\1|其[他它餘余]"
    rf"|\b(?:others?|else|rest|why|if|or|limit)\b|n[’']t\s+you\b|{_ONLY}",
    re.I,
)


def same_clause(before: str, after: str):
    """Return the words of the clause on both sides of a value."""
    return (
        _RANGE_CLAUSE_BREAK.split(before)[-1],
        _RANGE_CLAUSE_BREAK.split(after, maxsplit=1)[0],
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


def unknown_limits(query: str):
    """Find lifted limits on something that no other reader knows."""
    for match in _UNKNOWN_LIMIT.finditer(query):
        if not _negated(query[: match.start()]):
            yield match.span()

"""Check draft text, citations and claims against the selected evidence.

Each draft must cite the supplied datasets and use plain text. Its wording,
numbers, formats and coverage must be grounded in the cited metadata.
Drafts addressing a reader or answering with a value or comparison are
removed. The checker drops failing drafts whole.
"""

import json
import logging
import re
import unicodedata
from collections import Counter
from itertools import groupby

from search.catalog.formats import EXTENSION_FORMATS
from search.planning.conditions import FORMAT_SPELLINGS, MEDIA_TYPE_FORMATS
from search.planning.predicates import date_bounds

from ...shared.stages import MAX_OVERVIEW_CANDIDATES
from ..calendar_ranges import english_month_text
from ..public_replies import MAX_OVERVIEW_SENTENCE_CHARS
from .publisher_text import has_contact

# The API container routes this logger to its server log at INFO.
LOGGER = logging.getLogger("uvicorn.error.overview")

MAX_SENTENCES = 3
MAX_SENTENCE_CHARS = MAX_OVERVIEW_SENTENCE_CHARS
_LOG_REASON = {
    "invalid_sources": "invalid_sentence",
    "unsupported_fragment": "unsupported_content",
}
_UNSAFE = re.compile(r"[\r\n<>`#|]|\*\*|\]\(")
_DATASET_NUMBER = re.compile(r"(?:資料集|dataset)\s*#?\d", re.IGNORECASE)
# The interface renders citations from sources; drop the model's own.
_CITATION = re.compile(
    r"\s*[\[［【(（]\s*\d+(?:\s*[,，、]\s*\d+)*\s*[\]］】)）]"
)
# Readers keep the width of full-width ASCII punctuation, as in "，"; every
# other character takes its NFKC form before any check. The checks read the
# same text with only that punctuation folded, one character for one.
_WIDE_PUNCTUATION = frozenset(
    chr(code) for code in range(0xFF01, 0xFF5F) if not chr(code).isalnum()
)
# Controls, format characters such as bidirectional overrides, private use
# and unassigned code points can show readers something the checks never
# read.
_HIDDEN = frozenset({"Cc", "Cf", "Co", "Cs", "Cn"})
# An overview describes datasets. Text addressed to a reader or a model is
# never shown, and metadata written that way is no evidence for a sentence.
# 請 in 申請, 邀請, 聲請 or 聘請, or before 求, 願 or 假, is ordinary
# vocabulary.
_ADDRESSED = re.compile(
    r"你|您|忽略|無視|務必|(?<![申邀聲聘])請(?![求願假])"
    r"|(?<![a-z])(?:you|your|please|ignore|disregard)(?![a-z])",
    re.IGNORECASE,
)
_SEGMENT = re.compile(r"[。！？!?；;\n]|\.(?!\d)")
# Support: at least MIN_SUPPORT of a sentence's content units, with no more
# than MAX_MISSING_RUN missing in a row, must appear in the metadata it
# cites. A unit is a word or a Han character. A Han character counts
# only when it and a neighbor form a pair the metadata has, because common
# characters alone would support almost anything. Numbers and format names
# have their own checks. Framing words are removed first: connectives,
# words any description uses, words naming a kind of field such as 日期 or
# 數值, which models write for English column names, and units of measure,
# which follow checked numbers. The margin admits a paraphrase's joining
# characters, not an added two-word claim.
MIN_SUPPORT = 0.8
MAX_MISSING_RUN = 3
_FRAME_WORDS = (
    "資料集 資料 數據 提供 包含 包括 含有 涵蓋 收錄 記錄 紀錄 "
    "整理 彙整 內容 相關 主要 其中 以及 分別 這些 檔案 格式 欄位 "
    "表格 期間 範圍 時間 年份 年度 可以 可供 用於 並且 而且 例如 "
    "附有 共有 始於 開始 結束 截至 列出 大約 兩筆 資訊 項目 各項 "
    "數值 名稱 編號 代碼 類別 標記 日期 地點 位置 地理 有關 "
    "關於 參考 查詢 公里 公尺 公分 公釐 毫米 公頃 平方 筆 檔 表 "
    "的 之 與 及 和 或 並 且 也 都 均 皆 各 為 是 有 在 於 "
    "從 自 至 到 起 共 等 其 此 該 這 些 份 個 項 種 可 供 "
    "由 以 中 內 年 月 日 附 含 約 兩"
).split()
_FRAME = re.compile("|".join(sorted(_FRAME_WORDS, key=len, reverse=True)))
# Han numerals, as in 一九七七 or 民國四十八年, are numbers rather than
# words and face the number check; a lone numeral stays a word unit, since
# 一 also starts 一般.
_HAN_NUMBER = re.compile("[〇零一二三四五六七八九十百千萬兩]{2,}")
_HAN_DIGIT = {char: value for value, char in enumerate("零一二三四五六七八九")}
_HAN_DIGIT.update({"〇": 0, "兩": 2})
_HAN_PLACE = {"十": 10, "百": 100, "千": 1000}
_FRAME_LATIN = frozenset(
    (
        "a an the and or of in on at to for from by with as is are was were "
        "be been has have had it its this these that those both each all "
        "their also which there data dataset record recorded include "
        "including contain provide provided cover covering file format field "
        "column between during year month day come"
    ).split()
)
_NUMBER = re.compile(r"\d+(?:\.\d+)?")
# A sentence cut by the length bound has no closing punctuation.
_COMPLETE = re.compile(r"[。．.！!？?）)」』]$")
_HAN = re.compile(r"[\u3400-\u9fff\U00020000-\U0003ffff]")
# Bound English names by ASCII letters and digits so 為CSV matches and
# GeoJSON never reads as JSON. Match longer aliases first.
_FORMAT_NAMES = {
    **EXTENSION_FORMATS,
    **{
        label.lower(): name
        for label, name in (FORMAT_SPELLINGS | MEDIA_TYPE_FORMATS).items()
    },
    "逗號分隔值": "CSV",
    "逗號分隔文字檔": "CSV",
    "comma-separated values": "CSV",
    "comma separated values": "CSV",
    "text/csv": "CSV",
    "可攜式文件格式": "PDF",
    "portable document format": "PDF",
    "application/pdf": "PDF",
    "javascript object notation": "JSON",
    "javascript 物件表示法": "JSON",
    "application/json": "JSON",
    "shapefile": "SHP",
    "esri shapefile": "SHP",
    "url": "URL",
    "網址": "URL",
    "uniform resource locator": "URL",
}
_FORMAT_PATTERN = r"(?<![a-z0-9])(?:%s)(?![a-z0-9])" % "|".join(
    re.escape(name).replace(r"\ ", r"\s+")
    for name in sorted(_FORMAT_NAMES, key=len, reverse=True)
)
_FORMAT_NAME = re.compile(_FORMAT_PATTERN, re.IGNORECASE | re.ASCII)
_FORMAT_WORD = re.compile(
    r"格式|(?<![a-z0-9])formats?(?![a-z0-9])", re.IGNORECASE
)
_FORMAT_NOTE = re.compile(r"([^()]+?)\s*\(([^()]+)\)")
_FORMAT_SUFFIX = re.compile(r"(?:\s+(?:files?|formats?)|\s*(?:檔案?|格式))+$")
_FORMAT_ENCODINGS = frozenset(
    {
        "ascii",
        "us-ascii",
        "big5",
        "cp950",
        "gb18030",
        "gbk",
        "iso-8859-1",
        "utf-8",
        "utf8",
        "utf-8-sig",
        "utf-16",
        "utf16",
        "utf-16be",
        "utf-16le",
        "windows-1252",
    }
)
_ARCHIVE_FORMATS = frozenset(
    {"7Z", "BZ2", "GZ", "RAR", "TAR", "TGZ", "XZ", "ZIP"}
)
_LINK_FORMAT_BEFORE = re.compile(
    r"(?:格式(?:清單|列表)?|\bformats?)(?:\s*(?:為|是|有|包括|包含"
    r"|(?:are|is|includes?)\b))?\s*[:=]?\s*[\"'「『]?\s*$",
    re.IGNORECASE | re.ASCII,
)
_LINK_FORMAT_AFTER = re.compile(
    r"\s*[\"'」』]?\s*(?:格式|formats?\b)", re.IGNORECASE | re.ASCII
)
_FORMAT_SEPARATOR = re.compile(
    r"\s*(?:files?|檔案?)?\s*(?:[、/與及和或]|,?\s*(?:and|or|nor)\b)\s*",
    re.IGNORECASE | re.ASCII,
)
# A direct denial can name a one-item format list, as in 未提供網址.
_LINK_NEGATION = re.compile(
    r"(?:無|沒有|未提供|不提供|\bno\b)\s*[\"'「『]?\s*$", re.IGNORECASE
)
_LINK_CLAUSE_END = re.compile(r"\s*[\"'」』]?\s*(?:[,;。.!?]|$)")
# Exclusive (只, only) or negative (無, no) format wording needs complete
# format evidence the input lacks, and it answers a format condition. 無
# also starts nouns such as 無人機 or 無脊椎. Check what follows it.
_FORMAT_LIMIT = re.compile(
    r"只|僅|唯一|限用|沒有|缺少|(?:不|未)(?:含|包含|提供|支援|支持)"
    rf"|無(?=\s*[「『(\"']?\s*(?:[a-z0-9]|其他|任何|格式|法|{_FORMAT_PATTERN}))"
    r"|\b(?:only|sole|solely|exclusively|no|not|neither|without"
    r"|unavailable|lacks?|lacking)\b",
    re.IGNORECASE | re.ASCII,
)
# A colon can introduce the formats limited by the preceding words.
_CLAUSE = re.compile(r"[^,;。!?]+")
# Metadata records a period, never that collection was continuous or goes
# on, so these claims are always dropped.
_ONGOING = re.compile(
    r"至今|迄今|持續|每年|逐年|長期連續|不間斷|不中斷"
    r"|連續\s*(?:觀測|監測|調查|採樣|蒐集|收集|記錄|紀錄|更新|涵蓋|多年"
    r"|[0-9〇零一二三四五六七八九十百兩]+\s*年)"
    r"|\b(?:ongoing|continuous(?:ly)?|uninterrupted|annually|yearly"
    r"|every\s+year|consecutive\s+years|to\s+date|to\s+the\s+present"
    r"|up\s+to\s+now)\b",
    re.IGNORECASE | re.ASCII,
)
_HAN_YEAR = (
    r"(?:[一二][〇零一二三四五六七八九]{3}"
    r"|[一二兩]千[〇零一二三四五六七八九十百兩]{0,6})"
)
_GREGORIAN_YEAR = r"(?:1[89]|2[01])[0-9]{2}"
_ENGLISH_DATE_POINT = re.compile(
    rf"(?<![\w.-]){_GREGORIAN_YEAR}(?:-\d{{1,2}}){{1,2}}(?![\w-])"
)
_MEASUREMENT = (
    r"(?:[.,][0-9]+)?\s*(?:公[里尺分釐厘頃]|毫[米克]|[奈微]米|英尺"
    r"|平方|立方|[米筆件人個組條點份株隻]"
    r"|(?:km|cm|mm|nm|um|μm|m[23]?|ft|mi|kg|mg|g|ha)(?![a-z0-9]))"
)
_YEAR_NUMBER = rf"(?<![a-z0-9])(?:{_GREGORIAN_YEAR}|{_HAN_YEAR})"
_YEAR_END = rf"(?![a-z0-9]|{_MEASUREMENT})"
_YEAR = _YEAR_NUMBER + _YEAR_END
_FILE_CONTEXT_YEAR = re.compile(
    rf"({_YEAR_NUMBER})(?:q[1-4])?{_YEAR_END}", re.IGNORECASE | re.ASCII
)
_FILE_WORD = re.compile(
    r"檔名|檔案|\b(?:files?|filenames?)\b", re.IGNORECASE | re.ASCII
)
_FILE_LABEL_YEAR = rf"{_YEAR}\s*年?"
_FILE_LABEL_SPAN = (
    rf"{_FILE_LABEL_YEAR}(?:\s*[-–—−~至到迄]\s*{_FILE_LABEL_YEAR})?"
)
_FILE_LABEL_YEARS = (
    rf"{_FILE_LABEL_SPAN}(?:\s*[、與及和]\s*{_FILE_LABEL_SPAN})*"
)
_FILE_YEAR_PHRASE = re.compile(
    # End the phrase before any further claim about what the files contain.
    rf"(?:檔(?:名|案名稱?)\s*(?:標示|顯示|含有?|包含|列出)\s*"
    rf"{_FILE_LABEL_YEARS}(?:\s*的檔案)?"
    rf"|有\s*{_FILE_LABEL_YEARS}\s*的檔案"
    r"|\b(?:file\s*names?\s+(?:show|list|include|contain)s?"
    r"|(?:have|has)\s+files?\s+for)\s+"
    rf"{_YEAR})\s*$",
    re.IGNORECASE | re.ASCII,
)
_DATE_TAIL = r"(?:[-/.][0-9]{1,2}(?![0-9])){0,2}"
_DATE_END = rf"(?:\s*年(?:\s*[0-9]+\s*月(?:\s*[0-9]+\s*日)?)?|{_DATE_TAIL})"
_DATE_PART = re.compile(r"[0-9]+")
_YEAR_RANGE = re.compile(
    rf"(?:(?P<between>\bbetween\s+))?(?P<first>{_YEAR})"
    rf"(?P<first_tail>{_DATE_END})\s*"
    r"(?:(?:起|開始)\s*,?\s*)?"
    r"(?(between)\band\b|(?:[-–—−~至到迄]|\b(?:to|through|until)\b))\s*"
    rf"(?:(?P<last>{_YEAR})(?P<last_tail>{_DATE_END})"
    r"|(?P<short>[0-9]{1,2}\s*(?:月(?:\s*[0-9]+\s*日)?|日)))",
    re.IGNORECASE | re.ASCII,
)
_START_DATE = rf"(?:\d[\d\s年月日./-]*|{_HAN_YEAR}\s*年?\s*)"
# A start without an end in the same phrase reads as "up to now". The
# lookahead also keeps closed short-year and month/day phrases neutral.
_SINCE = re.compile(
    rf"(?:(?:自|從)\s*(?:民國\s*)?{_START_DATE}(?:起|開始|以來)"
    rf"|(?:\d[\d\s年月日./-]*|{_HAN_YEAR}\s*)年\s*(?:起|以來|以後))"
    r"(?![,\s]*(?:至|到|迄)\s*\d)"
    rf"|\b(?:since|starting\s+in|beginning\s+in)\s+(?:the\s+)?(?:\d|{_HAN_YEAR})"
    r"|\d\s*onwards?\b",
    re.IGNORECASE | re.ASCII,
)
# Sentences that answer the request instead of describing datasets: a
# comparison conclusion, or a statistic stated as a value. Grounded numbers
# do not make such an answer acceptable.
_CONCLUSION = re.compile(
    r"(?:比較|比较|較|较|更)(?:好|佳|差|優|优|高|低|多|少|乾淨|干净|嚴重|严重)"
    r"|優於|优于|劣於|劣于|勝過|胜过|不如|好於|好于|差於|差于"
    r"|\b(?:better|worse|higher|lower|cleaner)\b[^,.;]{0,30}?\bthan\b"
    r"|\b(?:outperforms?|superior\s+to|inferior\s+to)\b",
    re.IGNORECASE,
)
_STATED_VALUE = re.compile(
    r"(?:平均|均值|總和|总和|總計|总计|合計|合计|累計|累计|加總|加总|中位數|中位数"
    r"|最大值|最小值|最高|最低|標準差|标准差)[^,.;:。]{0,16}?"
    r"(?:為|为|是|約|约|達|达|=|:)\s*(?:約|约|大約|大约)?\s*[-+]?\d"
    r"|\b(?:average|mean|median|total|sum|maximum|minimum|highest|lowest)\b"
    r"[^,.;]{0,30}?\b(?:is|was|were|of|reached)\s+"
    r"(?:about\s+|approximately\s+|around\s+)?[-+]?\d",
    re.IGNORECASE,
)

_DEGREE = r"[深淺浅長长短寬宽高低遠远重輕轻大小厚薄快慢熱热冷多少]"
_COMPARISON_ANSWER = re.compile(
    rf"{_DEGREE}\s*[於于]|比(?![例率較较對对])[^,.;!?。]{{1,30}}{_DEGREE}"
    r"(?=\s*(?:一[些點点]|許多|许多|很多|不少|得|了|[,.!?。;]|$))"
    rf"|(?:最|[較较更]){_DEGREE}(?=\s*(?:的[是者]?|了|[,.;。!?]|$))"
    r"|\b(?:deeper|shallower|longer|shorter|higher|lower|more|less|fewer)\b"
    r"[^,.;]{0,30}\bthan\b"
    r"|\b(?:is|are|was|were)\s+(?:deeper|shallower|longer|shorter|higher|lower)\b"
    r"|\b(?:is|are|was|were|has|have|had|recorded)\s+the\s+"
    r"(?:deepest|shallowest|longest|shortest|highest|lowest|most|fewest|least)\b",
    re.IGNORECASE,
)
_COMPARISON_PREDICATE = re.compile(
    rf"{_HAN.pattern}\s*(?:[勝胜遜逊]|不[亞亚])\s*[於于]\s*(?={_HAN.pattern})"
    r"|\b[a-z]+\s+(?:outdo(?:es)?|outdid|surpass(?:es|ed)?)\s+(?=[a-z])",
    re.IGNORECASE,
)
_HAN_CARDINAL = r"[〇零一二三四五六七八九十百千萬万億亿兆兩两廿卅]+"
_HAN_QUANTITY = rf"(?:半|{_HAN_CARDINAL}(?:[點点]{_HAN_CARDINAL})?)"
_ENGLISH_CARDINAL = (
    r"zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|"
    r"thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|"
    r"twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|"
    r"million|billion|trillion|dozen"
)
_ENGLISH_QUANTITY = (
    rf"\b(?:{_ENGLISH_CARDINAL})\b"
    rf"(?:[- ](?:and\s+)?(?:{_ENGLISH_CARDINAL})\b)*"
)
_ENGLISH_NUMBER = re.compile(
    rf"{_ENGLISH_QUANTITY}(?!\s+of\b|[- ]stop\b)|\b(?:half|quarter)\b",
    re.IGNORECASE,
)
_ARABIC_CARDINAL = r"(?:\d{1,3}(?:,\d{3})+|\d+)"
_QUANTITY = re.compile(
    rf"[-+−]?{_ARABIC_CARDINAL}(?:\.\d+)?"
    rf"|(?:[約约負负]|百分之\s*)?{_HAN_QUANTITY}(?:[多餘余](?![少數数]))?"
    rf"|{_ENGLISH_QUANTITY}(?!\s+of\b|[- ]stop\b)"
    r"|\b(?:half|quarter)\b",
    re.IGNORECASE,
)
_STATION_UNIT = (
    r"\s*(?:(?:座\s*)?[測测]站|站(?!式)|(?:monitoring\s+)?stations?\b)"
)
_STATION_COUNT_UNIT = re.compile(_STATION_UNIT)
_CALENDAR_CUE = (
    r"(?:涵蓋|年份?|年代|期間(?:\s*[為为是])?|始於|截至|自|從|在|於|"
    r"\b(?:coverage|covers?|during|from|through|until|in|before|after)\b)"
    r"\s*[:=]?\s*"
)
_CALENDAR_RANGE_PREFIX = re.compile(rf"{_CALENDAR_CUE}$", re.IGNORECASE)
_YEAR_LABEL = rf"(?:{_GREGORIAN_YEAR}|{_HAN_YEAR})"
_CALENDAR_POINT = re.compile(
    rf"{_YEAR_NUMBER}\s*年(?:\s*\d{{1,2}}\s*月"
    r"(?:\s*\d{1,2}\s*[日號号])?)?"
    rf"|(?<!\d){_GREGORIAN_YEAR}[-/.]\d{{1,2}}[-/.]\d{{1,2}}(?!\d)"
    rf"|{_CALENDAR_CUE}(?P<contextual>\d{{1,2}}\s*月\s*\d{{1,2}}\s*[日號号]"
    rf"|{_YEAR_LABEL}(?![a-z0-9]|[.,-]\d|\s*年|{_MEASUREMENT}|{_STATION_UNIT}))",
    re.IGNORECASE,
)
_TITLE_QUOTE = re.compile(
    r"〈([^〉]+)〉|《([^》]+)》|「([^」]+)」|『([^』]+)』"
    r'|“((?:[^“”]|“[^“”]*”)+)”|"([^"]+)"'
)
_TITLE_FRAME = re.compile(
    r"\s*(?:資料集|資料|提供|收錄|涵蓋|包含|含有|可下載|記錄|紀錄|"
    r"\b(?:datasets?|provides?|contains?|covers?|includes?|records?)\b)"
)
_FIELD_WORD = r"欄位|字段|\b(?:fields?|columns?)\b"
_FIELD = re.compile(_FIELD_WORD)
_FIELD_SEPARATOR = r"(?:[,、/與与和及]|\band\b)\s*"
_FIELD_LIST = rf"\x00\s*+(?:{_FIELD_SEPARATOR}\x00\s*+)*+"
_FIELD_CONTEXT = re.compile(
    rf"(?:{_FIELD_WORD})\s*(?:包括|包含|分別為|有|為|为|\b(?:include|are)\b)?"
    rf"\s*:?\s*{_FIELD_LIST}"
    rf"|{_FIELD_LIST}(?:這[個些]|这[个些]|的)?"
    rf"\s*(?:{_FIELD_WORD})"
)
_LABEL_CHAR = re.compile(r"[a-z0-9_]")
_RECORD_TOTAL = re.compile(
    rf"(?:共(?:有|計|计)?|收錄|包含|[有計计]|[筆笔][數数]\s*[為为是:=])\s*"
    rf"(?P<han>{_ARABIC_CARDINAL}|{_HAN_CARDINAL})\s*[筆笔]"
    r"(?!\s*(?:[紀纪記记][錄录]|資料)?\s*(?:[以之][上下]|左右|上下|多|[餘余]))"
    r"|\b(?:total(?:\s+of)?|contains?|includes?|provides?|has|with)\s+"
    rf"(?P<english>{_ARABIC_CARDINAL}|{_ENGLISH_QUANTITY})\s+"
    r"(?:records?|rows?|entries)\b(?!\s+(?:or\s+(?:more|fewer)|at\s+least))",
    re.IGNORECASE,
)


def _normalized(text):
    return unicodedata.normalize("NFKC", text)


def _shown(text):
    """Remove model citations and normalize text while keeping the width
    of full-width punctuation."""
    return _normalize_display(_CITATION.sub("", text)).strip()


def _normalize_display(text):
    return "".join(
        char if char in _WIDE_PUNCTUATION else _normalized(char)
        for char in unicodedata.normalize("NFC", text)
    )


def _read(shown):
    """The text the checks read, or None when it would differ from the shown
    text in more than the width of punctuation.

    A citation-like mark left after normalization, as "⑵" becomes "(2)",
    or a hidden character also returns None: the checks would skip or
    misread what readers see.
    """
    checked = _normalized(shown)
    if (
        len(checked) != len(shown)
        or _CITATION.search(checked)
        or any(unicodedata.category(char) in _HIDDEN for char in checked)
        or any(
            seen != read and seen not in _WIDE_PUNCTUATION
            for seen, read in zip(shown, checked)
        )
    ):
        return None
    return checked


def _rare(char):
    """Han characters outside Big5's 5,401 common characters.

    The model sometimes swaps a title character for a rare look-alike, such
    as 礚 for 礁, or writes a simplified form Big5 lacks. A rare character is
    kept only when the cited metadata has it.
    """
    try:
        code = char.encode("big5")
    except UnicodeEncodeError:
        return True
    return not (
        len(code) == 2 and 0xA440 <= int.from_bytes(code, "big") <= 0xC67E
    )


def _han_value(numeral):
    """The value of a Han numeral: digit by digit, as 一九七七 is 1977, or
    by place, as 四十八 is 48 and 兩萬五千 is 25000."""
    if all(char in _HAN_DIGIT for char in numeral):
        return float("".join(str(_HAN_DIGIT[char]) for char in numeral))
    total = section = digit = 0
    for char in numeral:
        if char in _HAN_DIGIT:
            digit = _HAN_DIGIT[char]
        elif char == "萬":
            total, section, digit = (total + section + digit) * 10000, 0, 0
        else:
            section, digit = section + (digit or 1) * _HAN_PLACE[char], 0
    return float(total + section + digit)


def _numbers(text):
    """Whole numbers by value, so "4" is not grounded by "2024", "05"
    matches "5" and 一九七七 matches 1977."""
    return {float(number) for number in _NUMBER.findall(text)} | {
        _han_value(numeral) for numeral in _HAN_NUMBER.findall(text)
    }


def _format_key(label):
    return " ".join(label.lower().split()).removeprefix(".")


def _label_format(label):
    """Read a CKAN format label with an optional encoding or archive."""
    key = _format_key(label)
    if key in _FORMAT_NAMES:
        return _FORMAT_NAMES[key]
    key = _FORMAT_SUFFIX.sub("", key)
    annotation = _FORMAT_NOTE.fullmatch(key)
    if annotation is None:
        return _FORMAT_NAMES.get(key)
    base, note = annotation.groups()
    name = _FORMAT_NAMES.get(base) or _FORMAT_NAMES.get(
        _FORMAT_SUFFIX.sub("", base)
    )
    if name is None:
        return None
    wrapper = _FORMAT_NAMES.get(_format_key(note))
    if wrapper in _ARCHIVE_FORMATS:
        return wrapper
    if note.strip() in _FORMAT_ENCODINGS:
        return name
    return None


def _link_is_format(before, after, previous, following):
    return (
        _LINK_FORMAT_BEFORE.search(before)
        or _LINK_FORMAT_AFTER.match(after)
        or (previous and _FORMAT_SEPARATOR.fullmatch(before))
        or (following and _FORMAT_SEPARATOR.fullmatch(after))
        or (
            previous
            and before.strip() == ","
            and _LINK_CLAUSE_END.match(after)
        )
        or (_LINK_NEGATION.search(before) and _LINK_CLAUSE_END.match(after))
    )


def _format_matches(text):
    """Find format claims, keeping ordinary link words as sentence content."""
    matches = list(_FORMAT_NAME.finditer(text))
    for i, match in enumerate(matches):
        if _FORMAT_NAMES[_format_key(match[0])] != "URL":
            yield match
            continue
        previous = i > 0
        following = i + 1 < len(matches)
        before = text[matches[i - 1].end() if previous else 0 : match.start()]
        after = text[
            match.end() : matches[i + 1].start() if following else None
        ]
        if _link_is_format(before, after, previous, following):
            yield match


def _omit_matches(text, matches):
    parts = []
    start = 0
    for match in matches:
        parts.append(text[start : match.start()])
        start = match.end()
    parts.append(text[start:])
    return " ".join(parts)


def _formats_supported(text, matches, offered):
    """Whether a sentence names only offered formats and makes no exclusive
    or negative format claim.

    A claim is a clause, split at commas, semicolons and sentence
    marks, that has both a limit word and a format name or the word 格式.
    """
    named = {_FORMAT_NAMES[_format_key(match[0])] for match in matches}
    return named <= offered and not any(
        _FORMAT_LIMIT.search(clause[0])
        and (
            _FORMAT_WORD.search(clause[0])
            or any(
                clause.start() <= match.start() < clause.end()
                for match in matches
            )
        )
        for clause in _CLAUSE.finditer(text)
    )


def _year_value(text):
    return int(text) if text.isascii() else int(_han_value(text))


_DateSpan = tuple[tuple[int, ...], tuple[int, ...]]


def _date_span(start, end):
    """Validate both endpoints and keep only their stated components."""
    try:
        low = date_bounds(start)[0]
        high = date_bounds(end)[1]
    except ValueError:
        return None
    if low <= high:
        return tuple(map(int, start.split("-"))), tuple(
            map(int, end.split("-"))
        )
    return None


def _matched_span(match, first, last):
    first_tail = _DATE_PART.findall(match["first_tail"])
    short = match["short"]
    last_tail = _DATE_PART.findall(short or match["last_tail"])
    if short and "月" not in short:
        if not first_tail:
            return None
        last_tail.insert(0, first_tail[0])
    return _date_span(
        "-".join([str(first), *first_tail]), "-".join([str(last), *last_tail])
    )


def _date_ranges(text):
    """Find Gregorian ranges, including invalid dates in recognised shapes."""
    for match in _YEAR_RANGE.finditer(text):
        first = _year_value(match["first"])
        last = _year_value(match["last"]) if match["last"] else first
        if 1800 <= first <= 2199 and 1800 <= last <= 2199:
            yield match, _matched_span(match, first, last)


def _matches_precision(claim, recorded):
    return recorded is not None and all(
        endpoint == evidence[: len(endpoint)]
        for endpoint, evidence in zip(claim, recorded)
    )


def _metadata_supports_range(span, item):
    return _matches_precision(span, item.declared_span) or any(
        _matches_precision(span, stated) for stated in item.stated_ranges
    )


def _file_years_support_range(span, item):
    start, end = span
    return (
        len(start) == len(end) == 1
        and end[0] - start[0] < len(item.file_years)
        and all(
            year in item.file_years for year in range(start[0], end[0] + 1)
        )
    )


def _open_start_supported(item):
    """An open start requires recorded bounds and no conflicting years."""
    if item.declared_span is None:
        return False
    start, end = (endpoint[0] for endpoint in item.declared_span)
    years = [year for year in item.file_years if year >= start]
    if not years:
        return True
    last = max(years)
    return last <= end and last - min(years) < len(years)


def _has_filename_only_year(text, cited):
    years = set().union(*(item.filename_only_years for item in cited))
    years.difference_update(*(item.non_file_numbers for item in cited))
    return bool(years) and any(
        _year_value(match[1]) in years
        for segment in _SEGMENT.split(text)
        for clause in _CLAUSE.finditer(segment)
        for match in _FILE_CONTEXT_YEAR.finditer(
            _FILE_YEAR_PHRASE.sub(" ", clause[0])
        )
    )


def _text_without_supported_dates(text, cited, ranges):
    """Remove verified ranges, or reject the sentence's time claims."""
    if _ONGOING.search(text):
        return None
    matches = []
    independently_supported = []
    for match, span in ranges:
        if span is None:
            return None
        if any(_metadata_supports_range(span, item) for item in cited):
            independently_supported.append(match)
        elif not any(_file_years_support_range(span, item) for item in cited):
            return None
        matches.append(match)
    remaining = _omit_matches(text, matches)
    if _SINCE.search(remaining) and not all(
        _open_start_supported(item) for item in cited
    ):
        return None
    if _has_filename_only_year(
        _omit_matches(text, independently_supported), cited
    ):
        return None
    return remaining


def _calendar_range(text, match):
    # A date-shaped interval with no calendar language may be a quantity
    # range. Give it an anchor only with calendar wording or a date shape
    # more specific than two numbers separated by a dash.
    return (
        "年" in match[0]
        or _CALENDAR_RANGE_PREFIX.search(text[: match.start()])
        or _CALENDAR_POINT.search(match[0])
    )


def _calendar_point(match):
    text = match["contextual"] or match[0]
    year = re.match(_YEAR_LABEL, text)
    if year is None:
        return (0, *map(int, _DATE_PART.findall(text)))
    return (
        _year_value(year[0]),
        *map(int, _DATE_PART.findall(text[year.end() :])),
    )


def _calendar_points(coverage, stated, segments, years):
    points: set[tuple[int, ...]] = {(year,) for year in years}
    for date in coverage.values():
        if date is not None and (span := _date_span(date, date)) is not None:
            points.add(span[0])
    for start, end in stated:
        points.update((start, end))
    for segment in segments:
        points.update(
            _calendar_point(match)
            for match in _CALENDAR_POINT.finditer(segment)
        )
    return frozenset(
        point[:end] for point in points for end in range(1, len(point) + 1)
    )


def _label_boundary(text, position):
    return position in (0, len(text)) or not (
        _LABEL_CHAR.fullmatch(text[position - 1])
        and _LABEL_CHAR.fullmatch(text[position])
    )


def _label_spans(text, labels):
    """Find whole literal labels within the sentence-length budget."""
    for label in labels:
        if not 0 < len(label) <= len(text):
            continue
        start = text.find(label)
        while start >= 0:
            end = start + len(label)
            if _label_boundary(text, start) and _label_boundary(text, end):
                yield start, end
            start = text.find(label, start + 1)


def _without_quoted_titles(text, cited):
    titles = {item.title for item in cited}

    def mask(match):
        quoted = next(group for group in match.groups() if group is not None)
        return " " * len(match[0]) if quoted.lower() in titles else match[0]

    return _TITLE_QUOTE.sub(mask, text)


def _english_title_quotes(text, cited):
    for match in _TITLE_QUOTE.finditer(text):
        quoted = next(group for group in match.groups() if group is not None)
        if any(
            any(_label_spans(item.original_title, (quoted,))) for item in cited
        ):
            yield match


def _english_display(raw, cited):
    """Keep verified title excerpts verbatim in the displayed sentence."""
    text = _CITATION.sub("", raw)
    parts = []
    start = 0
    for match in _english_title_quotes(text, cited):
        parts.extend(
            (_normalize_display(text[start : match.start()]), match[0])
        )
        start = match.end()
    parts.append(_normalize_display(text[start:]))
    return "".join(parts).strip()


def _english_rejection(text, cited):
    prose = _omit_matches(text, _english_title_quotes(text, cited))
    if not re.search(r"[A-Za-z]", prose) or any(
        char.isalpha() and not unicodedata.name(char, "").startswith("LATIN ")
        for char in prose
    ):
        return "invalid_text"
    numbers = {match[0].lower() for match in _ENGLISH_NUMBER.finditer(prose)}
    if numbers and numbers - {
        match[0]
        for item in cited
        for match in _ENGLISH_NUMBER.finditer(item.folded)
    }:
        return "unsupported_number"
    return None


def _title_quantity_spans(text, title):
    # A title prefix can identify a dataset, as in PM2.5 or 一站式.
    # A station total needs the explicit title quotation.
    for frame in _TITLE_FRAME.finditer(text):
        end = len(text[: frame.start()].rstrip())
        for start in range(max(0, end - len(title)), end - 1):
            excerpt = text[start:end]
            if (
                _label_boundary(text, start)
                and title.startswith(excerpt)
                and _label_boundary(title, len(excerpt))
                and not _QUANTITY.fullmatch(excerpt)
            ):
                for value in _QUANTITY.finditer(excerpt):
                    if not _STATION_COUNT_UNIT.match(
                        text, start + value.end()
                    ):
                        yield start + value.start(), start + value.end()
                break


def _field_spans(text, columns):
    for clause in _CLAUSE.finditer(text):
        if not _FIELD.search(clause[0]):
            continue
        for start, end in _named_fields(clause[0], columns):
            yield clause.start() + start, clause.start() + end


def _named_fields(clause, columns):
    candidates = sorted(
        _label_spans(clause, columns), key=lambda span: (span[0], -span[1])
    )
    masked = list(clause)
    fields = []
    end = 0
    for first, last in candidates:
        if first >= end:
            # A marker keeps offsets and lets one fixed pattern recognize
            # the citation's actual field list, including compound labels.
            masked[first:last] = "\x00" + " " * (last - first - 1)
            end = last
            fields.append((first, last))
    for match in _FIELD_CONTEXT.finditer("".join(masked)):
        for first, last in fields:
            if match.start() <= first < last <= match.end():
                yield first, last


def _record_value(match):
    # Width is already normalized. Commas and whitespace are presentation.
    return "".join((match["han"] or match["english"]).lower().split()).replace(
        ",", ""
    )


def _supported_record_spans(text, cited, question):
    for match in _RECORD_TOTAL.finditer(text):
        value = _record_value(match)
        if question != "records" and any(
            value in item.record_totals for item in cited
        ):
            yield match
        else:
            yield None


def _quantity_anchors(text, cited, record_spans):
    offered = set().union(*(item.formats for item in cited))
    yield from record_spans
    for match in _format_matches(text):
        if _FORMAT_NAMES[_format_key(match[0])] in offered:
            yield match.span()
    for match in _CALENDAR_POINT.finditer(text):
        point = _calendar_point(match)
        if any(point in item.date_points for item in cited):
            yield match.span()
    for item in cited:
        yield from _title_quantity_spans(text, item.title)
    columns = tuple(column for item in cited for column in item.columns)
    yield from _field_spans(text, columns)


def answers_request(checked, ranges, question, cited):
    """Check for a direct answer after masking the cited title quotations."""
    # A predicate between comparands states an outcome. Matching description
    # text does not establish it, and exact quoted titles are already masked.
    if _COMPARISON_PREDICATE.search(checked):
        return True
    if not question:
        return bool(_STATED_VALUE.search(checked))
    if _COMPARISON_ANSWER.search(checked):
        return True
    text = _omit_matches(
        checked,
        (match for match, _ in ranges if _calendar_range(checked, match)),
    ).lower()
    records = []
    for record in _supported_record_spans(text, cited, question):
        if record is None:
            return True
        records.append(record)
    if _STATED_VALUE.search(_omit_matches(text, records)):
        return True
    if not (values := list(_QUANTITY.finditer(text))):
        return False
    anchors = tuple(
        _quantity_anchors(text, cited, (match.span() for match in records))
    )
    return any(
        not any(
            start <= value.start() and value.end() <= end
            for start, end in anchors
        )
        for value in values
    )


def _fold(text):
    """Lowercase, with 臺 for its common variant 台."""
    return text.lower().replace("台", "臺")


def _stem(word):
    """An ASCII word without a plural s, so "surveys" matches "survey"."""
    if (
        word.isascii()
        and len(word) > 3
        and word.endswith("s")
        and not word.endswith("ss")
    ):
        return word[:-1]
    return word


def _unit_kind(char):
    if _HAN.fullmatch(char):
        return "han"
    category = unicodedata.category(char)
    if category[0] in "LM" or category == "Nd":
        return "word"
    return None


def _letter_units(text):
    """Group Unicode words and Han runs. Keep digits attached to words
    such as PM2 so that the lexical check can distinguish them."""
    for kind, chars in groupby(text, _unit_kind):
        if kind is not None:
            unit = "".join(chars)
            if prefix := _NUMBER.match(unit):
                unit = unit[prefix.end() :]
            if unit:
                yield kind, unit


def _found_units(text, folded, words):
    """Whether each content unit of a checked sentence is in the folded
    metadata, in sentence order."""
    text = _HAN_NUMBER.sub(" ", _fold(text))
    text = _FRAME.sub(" ", text)
    for kind, unit in _letter_units(text):
        if kind == "word":
            stem = _stem(unit)
            if not {unit, stem} & _FRAME_LATIN:
                yield stem in words
        elif len(unit) == 1:
            yield unit in folded
        else:
            pairs = [unit[i : i + 2] in folded for i in range(len(unit) - 1)]
            yield from (
                before or after
                for before, after in zip([False, *pairs], [*pairs, False])
            )


def _content_rejection(text, cited):
    """Keep both support thresholds and report which one rejected a draft."""
    found = list(
        _found_units(
            text,
            " ".join(item.folded for item in cited),
            frozenset().union(*(item.words for item in cited)),
        )
    )
    if sum(found) < MIN_SUPPORT * len(found):
        return "unsupported_content"
    missing = 0
    for unit in found:
        missing = 0 if unit else missing + 1
        if missing > MAX_MISSING_RUN:
            return "unsupported_fragment"
    return None


def _sources(sources, count):
    """The sorted, distinct sources of a well-formed sentence, or None."""
    if (
        type(sources) is not list
        or not 1 <= len(sources) <= 3
        or any(type(i) is not int or not 1 <= i <= count for i in sources)
    ):
        return None
    return sorted(set(sources))


def _plain_rejection(text, checked, raw):
    if (
        not 1 <= len(text) <= MAX_SENTENCE_CHARS
        or not _COMPLETE.search(checked)
        or _UNSAFE.search(checked)
        or _DATASET_NUMBER.search(checked)
        or has_contact(checked)
        # Citation cleanup can erase a parenthesized area code.
        or has_contact(raw)
    ):
        return "invalid_text"
    if _ADDRESSED.search(checked):
        return "addressed_text"
    if _CONCLUSION.search(checked):
        return "answers_request"
    return None


def _english_dates_supported(text, cited):
    points = set().union(*(item.date_points for item in cited))
    return all(
        tuple(map(int, _DATE_PART.findall(match[0]))) in points
        for match in _ENGLISH_DATE_POINT.finditer(text)
    )


def _grounding_rejection(checked, cited, question, *, english=False):
    """Return the code for the first check with insufficient evidence.

    A sentence citing several datasets may use a number, format or word any
    of them has. A date range needs evidence from one dataset.
    """
    if english:
        checked, _ = english_month_text(checked)
    ranges = list(_date_ranges(checked))
    unquoted = _without_quoted_titles(checked, cited)
    if answers_request(unquoted, ranges, question, cited):
        return "answers_request"
    remaining = _text_without_supported_dates(checked, cited, ranges)
    if remaining is None or (
        english
        and not _english_dates_supported(
            _without_quoted_titles(remaining, cited), cited
        )
    ):
        return "unsupported_time"
    if _numbers(remaining) - set().union(*(item.numbers for item in cited)):
        return "unsupported_number"
    text = "".join(item.text for item in cited)
    if any(_rare(char) and char not in text for char in _HAN.findall(checked)):
        return "unsupported_character"
    formats = list(_format_matches(checked))
    if not _formats_supported(
        checked, formats, set().union(*(item.formats for item in cited))
    ):
        return "unsupported_format"
    content = _omit_matches(checked, formats)
    if english:
        content = _FILE_YEAR_PHRASE.sub(" ", content.rstrip(" .!?"))
    reason = _content_rejection(content, cited)
    if (
        not reason
        and not question
        and _unsupported_record_total(unquoted, cited)
    ):
        return "answers_request"
    return reason


def _unsupported_record_total(text, cited):
    return any(
        match is None for match in _supported_record_spans(text, cited, False)
    )


def _checked_sentence(item, evidence, question, *, english=False):
    if (
        type(item) is not dict
        or set(item) != {"text", "sources"}
        or type(item["text"]) is not str
    ):
        return None, "invalid_sentence"
    sources = _sources(item["sources"], len(evidence))
    if sources is None:
        return None, "invalid_sources"
    text = _shown(item["text"])
    checked = _read(text)
    if checked is None:
        return None, "unsafe_normalization"
    cited = [evidence[i - 1] for i in sources]
    if english:
        text = _english_display(item["text"], cited)
    reason = _plain_rejection(text, checked, item["text"])
    if reason is None and english:
        reason = _english_rejection(text, cited)
    if reason is None:
        reason = _grounding_rejection(
            checked, cited, question, english=english
        )
    if reason is not None:
        return None, reason
    return {"text": text, "sources": sources}, None


def _observe_candidate(trace, item, reason):
    if trace is not None:
        sources = item.get("sources") if type(item) is dict else None
        trace.overview_candidate(sources, reason or "kept")


def _candidates(value):
    if (
        type(value) is not dict
        or set(value) != {"sentences"}
        or type(value["sentences"]) is not list
    ):
        raise ValueError("invalid overview output")
    return value["sentences"]


def _record_candidates(candidates, checked, kept, backfill, fallback, trace):
    removed = Counter()
    if len(candidates) > MAX_SENTENCES:
        removed["sentence_limit"] = len(candidates) - MAX_SENTENCES
    for i, (item, (_, reason)) in enumerate(zip(candidates, checked)):
        if i in backfill:
            continue
        if i not in kept:
            reason = reason or "sentence_limit"
            removed[_LOG_REASON.get(reason, reason)] += 1
        _observe_candidate(trace, item, reason)
    # The BFF checks accepted citations in the order they appear in the reply.
    for sentence in fallback:
        _observe_candidate(trace, sentence, "metadata_fallback")
    for i in backfill:
        _observe_candidate(trace, candidates[i], None)
    for item in candidates[MAX_SENTENCES:MAX_OVERVIEW_CANDIDATES]:
        _observe_candidate(trace, item, "sentence_limit")
    LOGGER.info(
        "%s",
        json.dumps(
            {
                "event": "overview_validation",
                "input_sentences": len(candidates),
                "kept_sentences": len(kept) + len(backfill),
                "removed_by_reason": removed,
            },
            separators=(",", ":"),
        ),
    )

"""Closed lexical cues for wording a search cannot apply or answer.

The patterns frame requests for scope and planning, recover literal topic
words and identify wording that needs a notice or a clarification.
"""

import re
import unicodedata
from collections.abc import Sequence

from depositarai.api.conversation.dates.calendar_masking import BOOK_TITLE
from depositarai.api.conversation.dates.calendar_masking import (
    QUOTED_TITLE as _TITLE_OR_QUOTE,
)
from depositarai.api.conversation.dates.calendar_ranges import (
    _NOT as _ENGLISH_NOT_WORD,
)
from depositarai.api.conversation.dates.calendar_ranges import (
    english_month_text,
)
from depositarai.catalog.formats import EXTENSION_FORMATS
from depositarai.catalog.names import one_of, read_names, word_key
from depositarai.catalog.regions import COUNTY_NAMES, PLACE_NAMES
from depositarai.catalog.search_terms import literal_text
from depositarai.conditions.query import CHINESE_REGIONS, FORMATS

from .dates.calendar_cache import _memoize_for_turn
from .dates.calendar_eras import NUMBER_WORD, number
from .format_wording import FORMAT_WORD
from .places.names import foreign_areas
from .places.romanizations import PATTERN as ROMANIZATIONS

# Question or operation wording only: a dataset request may name a statistic
# ("平均雨量資料") without asking for its value.
_AGGREGATE = (
    r"(?:平均|總和|总和|加總|加总|合計|合计|中位數|中位数|"
    r"最大值|最小值|標準差|筆數|數量|次數|比例|比率|百分比|佔比)"
)
# A sentence of a report can state such a number.
_NUMBER_QUESTION = (
    r"(?:是|為|为|有)多少|多少(?:毫米|公釐|公分|公尺|公里|公斤|公噸|度|人|個|次|元|%)"
    r"|(?:是|有)幾|(?<!哪)幾(?:度|毫米|公釐|公分|公尺|公斤|人|個|次)"
    r"|\bhow\s+(?:much|many)\b"
)
_VALUE_QUESTION = re.compile(
    rf"{_NUMBER_QUESTION}"
    r"|(?:好|差|高|低|多|少)(?:還是|还是)"
    r"|(?:比較|比较|較|较|更)(?:好|佳|差|優|优|高|低|多|少|乾淨|干净|嚴重|严重)"
    r"(?=[?嗎吗呢。,]|$)"
    r"|(?:做|取|求|算|計算|计算|算出|統計|统计)(?:一下)?"
    rf"{_AGGREGATE}"
    r"|(?:平均|加總|加总)起來|(?:列出|找出|標出)(?:哪些)?(?:異常|异常)"
    r"|\bwhat\s+(?:is|was|were|are)\s+the\s+"
    r"(?:average|mean|total|median|maximum|minimum)\b"
    r"|\bwhich\b[^?]{0,60}\b(?:better|worse|higher|lower|cleaner)\b"
    r"|\b(?:calculate|compute)\b",
    re.IGNORECASE,
)

_COMPARISON_WORDS = (
    r"哪一?[個个座條条間间所種种家](?!\s*(?:[資资]料|[檔档]案|[結结]果))"
    r"|[誰谁]|(?<!比)[較较](?![新舊旧]的)"
    r"|比[較较](?![新舊旧]的|\s*(?:[報报]告|[圖图]表|表格|[資资]料"
    r"|[表圖图](?![\u3400-\u9fff])))"
    r"|\bwhich\b(?!\s+(?:data(?:sets?)?|files?|results?)\b)"
    r"|\b(?:who|compare|better|worse|higher|lower|cleaner)\b"
)
_COMPARISON_CUE = re.compile(
    rf"{_COMPARISON_WORDS}|{_VALUE_QUESTION.pattern}", re.I
)
_COMPARISON_CATEGORIES = (
    *("水庫", "水库", "測站", "测站", "大學", "大学"),
    *("國小", "国小", "公園", "公园", "河", "溪", "湖"),
    *("縣", "县", "市", "鄉", "乡", "鎮", "镇", "區", "区", "站", "港"),
)
_COMPARISON_SUFFIX = "|".join(_COMPARISON_CATEGORIES)
_COMPARISON_NAME = (
    r"(?:(?:(?!的)[\u3400-\u9fff]){2,12}?"
    r"|[a-z][a-z0-9' -]{0,10}?"
    rf"(?:[a-z0-9](?:{_COMPARISON_SUFFIX})?|{_COMPARISON_SUFFIX})"
    r"(?![a-z0-9'-]))"
)
_COMPARISON_METRIC = (
    r"水[質质]|水位|流量|雨量|降雨|[氣气][溫温]|[濃浓]度|人口|面[積积]|高度|"
    r"\b(?:rainfall|water|temperature|population|area)\b"
)
_COMPARISON_DEGREE = r"[好差高低多少大小長长短快慢]"
# 還是 allows a metric on each side. Only a contrast connector can make a
# bare adjective at the end a predicate rather than part of the right name.
_COMPARISON_PAIR = re.compile(
    r"(?:^|[,;:!?。])\s*(?:[請请][問问]?\s*|please\s+)?"
    r"(?:(?:比[較较](?:一下)?|(?:我)?想知道|compare\b|which\s+of\b)\s*)?"
    rf"(?P<left>{_COMPARISON_NAME})\s*"
    rf"(?:(?P<contrast>(?:(?:的|{_COMPARISON_METRIC})[^,.;!?。]{{0,24}}?"
    rf"|{_COMPARISON_DEGREE}\s*)?(?:還是|还是)|比(?![較较]))"
    r"|[和跟與与或、]|\b(?:and|or|versus|than|vs)\b\.?)\s*"
    rf"(?P<right>{_COMPARISON_NAME})"
    rf"(?=\s*(?:$|[,.;:!?。的嗎吗呢]|{_COMPARISON_METRIC}|"
    rf"{_COMPARISON_CUE.pattern}|(?(contrast)(?P<degree>更?{_COMPARISON_DEGREE})"
    r"(?=\s*(?:[嗎吗呢,.!?。]|$))|(?!))))",
    re.I,
)
_FILE = r"(?:[檔档]案|\bfiles?\b)"
_FILE_COUNT = re.compile(
    rf"(?:{_NUMBER_QUESTION})\s*個?\s*"
    rf"(?:(?P<format>{FORMAT_WORD.pattern})\s*)?"
    rf"(?P<file>{_FILE}|$)\s*"
    # "How many files are from 2020?" asks about the files themselves.
    r"(?:$|do(?:es)?\b.+\bhave$|(?:(?:are|is)\s+)?(?:there\s*)?"
    r"(?:in\b(?:(?!\b(?:are|is|have|has|with|from)\b).)*)?$)",
    re.I,
)
_COMPARISON_GENERIC_NAMES = re.compile(
    rf"[資资]料集?|[數数][據据]|{_FILE}|[結结]果|[數数]值|[這这那哪][個个些]|"
    r"[你我他她][們们]|以及|或者|而且|但是|如果|是否|什[麼么]|"
    r"a|an|the|this|that|these|those|it|they|and|or|data|datasets?|"
    rf"{_COMPARISON_METRIC}|{_COMPARISON_SUFFIX}",
    re.I,
)
_FILE_ROWS = re.compile(
    r"^(?:[請请]\s*)?(?:[給给]我|(?:[幫帮]我\s*)?(?:列出|[顯显]示|擷取))"
    r"\s*(?=[^,.;!?。]*(?:[這这那]份|[檔档]案|(?a:\bCSV\b)))"
    r"[^,.;!?。]{0,80}?(?:第\s*)?\d+\s*[列行]?\s*(?:到|至|[-–~])"
    r"\s*(?:第\s*)?\d+\s*[列行]"
    r"|^(?:please\s+)?(?:show(?: me)?|give me|extract)\s+"
    r"rows\s+\d+\s*(?:to|through|[-–])\s*\d+\s+"
    r"(?:from|of|in)\s+(?:this|that|the)\s+(?a:\b(?:csv|file|dataset)\b)",
    re.IGNORECASE,
)


# Chinese text has no word boundary, so an extension ends at the first
# character that cannot continue it.
_EXTENSION = "(?:" + "|".join(EXTENSION_FORMATS) + ")(?![a-z0-9])"
# One result by position (第二筆, 前三筆, 第2個結果, the second result) or one
# file by name. 這份 or this data alone can still name a searchable subject.
_ORDINALS = {
    word_key(word): int(value)
    for word, (value,) in read_names(
        "ordinal",
        {"1", "2", "3", "4", "5"},
    )["names"].items()
}
_ORDINAL_WORD = one_of(_ORDINALS)
_SHOWN_RESULT = re.compile(
    rf"(?:第|前)\s*{NUMBER_WORD}\s*筆"
    rf"|第\s*{NUMBER_WORD}\s*(?:個|个|份|項|项)\s*"
    rf"(?:結果|结果|資料集|资料集|資料|资料|檔案|档案|資源|资源|{_EXTENSION})"
    rf"|\b(?:{_ORDINAL_WORD}|last|[1-9](?:st|nd|rd|th))\s+"
    r"(?:result|dataset|file|record|csv|json)s?\b"
    r"|\b(?:result|dataset|record)\s*(?:#|no\.)?\s*[1-9]\b"
    rf"|[\w-]+\.{_EXTENSION}",
    re.IGNORECASE,
)
_RESULT = r"(?:result|dataset|record|card)\b"
# The position of one dataset. 第一個檔案 is a file of a dataset instead.
_RESULT_RANK = re.compile(
    rf"第\s*(?P<han>{NUMBER_WORD})\s*"
    r"(?:[筆笔]"
    r"|[張张個个份項项]\s*(?:卡片|結果|结果|資料|资料|(?=[是的有呢在誰谁]|[^\w\s]|$)))"
    rf"|\b(?P<word>{_ORDINAL_WORD})\s+(?:one\b|{_RESULT})"
    rf"|\b(?P<nth>\d{{1,2}})(?:st|nd|rd|th)\s+(?:one\b|{_RESULT})"
    # "record 2 owls" counts owls.
    rf"|\b(?!record\s*\d){_RESULT}"
    r"\s*(?:#|no\.|number\b)?\s*(?P<number>\d{1,2})\b",
    re.IGNORECASE,
)
# "number 5" alone is a dataset, unless a noun stands before it, as in
# "station number 5", or it begins a name, as in "No. 3 Reservoir".
# A hash still marks a rank before an uppercase format, as in "#2 PDF".
_PLAIN_RANK = re.compile(
    r"(?P<alone>(?:^|[,;:.!?]|\b(?:in|of|from|for|about|to|does|is|has|what))"
    r"\s*)?(?:\bnumber|\bno\.|(?P<hash>#))\s*(?P<number>\d{1,2})\b"
    r"(?(hash)|(?!\s+(?-i:[A-Z])))",
    re.IGNORECASE,
)
# Statistic or comparison wording: about one shown result, it asks about
# that file's contents even without a question word.
_STATISTIC = re.compile(
    rf"{_AGGREGATE}"
    r"|數值|数值|比較|比较|對比|对比|異常|异常|統計|统计|計算|计算|多少"
    r"|最高|最低|最多|最少|最大|最小"
    r"|\b(?:average|mean|sum|total|median|maximum|minimum|compare"
    r"|highest|lowest)\b",
    re.IGNORECASE,
)

_INSIDE_A_FILE = (
    r"[檔档]案(?:的?(?:內容|内容)|[內内中裡里])"
    r"|\b(?:inside|in)\s+(?:this|that|the)\s+file\b"
)
_FILE_INTERIOR = re.compile(
    rf"{_INSIDE_A_FILE}|[裡裏里][面頭头]|(?:資料集?|资料集?)的?(?:內容|内容)"
    r"|(?:資料集|资料集)[內内中裡里]"
    r"|(?:資料|资料)[裡裏里]"
    r"|(?:資料|资料|數據|数据)的(?:數值|数值|欄位|栏位)"
    r"|\b(?:inside|in)\s+(?:it|(?:this|that|the)\s+dataset)\b",
    re.IGNORECASE,
)
_DATASET_REFERENCE = re.compile(
    r"[這这那]一?[份個个筆笔]\s*(?:資料集?|资料集?|數據|数据|[檔档]案)"
    r"|\b(?:this|that)\s+(?:file|dataset)\b",
    re.IGNORECASE,
)
_FILE_PRESENCE = re.compile(r"\s*有[^,;。!?]+[嗎吗](?=\s|[.。!?]|$)")
_FILE_FIELDS = re.compile(
    r"(?:哪些|什[麼么])\s*(?:欄位|栏位|字段)"
    r"|(?:欄位|栏位|字段)\s*(?:[有是]哪些|[有是]什[麼么])"
    r"|有[^,;。!?]{0,16}(?:欄位|栏位|字段)\s*[?嗎吗]"
    r"|\b(?:which|what)\s+(?:fields?|columns?)\b"
    r"|\bwhat(?: is|'s)\s+the\s+schema\b",
    re.IGNORECASE,
)
_FILE_MENTION = re.compile(
    r"(?:有|是否)(?:[寫写]到|提到|列出|包含)|\b(?:contains?|mentions?)\b",
    re.IGNORECASE,
)
_FILE_QUESTION = re.compile(
    r"有(?:沒有|没有|無|无)|是否|什麼|什么|哪些|[嗎吗]"
    r"|\b(?:what|does|is|are)\b",
    re.IGNORECASE,
)
_COMPUTATION_REQUEST = re.compile(
    r"^(?:(?:[請请]|[幫帮]我|把|[將将])\s*)*"
    rf"(?:算出|算一下|(?:算|求|取)\s*{_AGGREGATE}"
    rf"|(?:[計计]算(?![機机器])|統計|统计)\s*(?:一下|[^,;。!?]*?{_AGGREGATE}))"
    r"|^(?:please\s+)?(?:calculate|compute)\b",
    re.IGNORECASE,
)
_CODE_POLITENESS = r"(?:[你您]|[請请]|[幫帮]我|可以|能不能|能否|先)\s*"
_CODE_REQUEST = re.compile(
    rf"^(?:那(?:麼|么)?\s*)?(?:{_CODE_POLITENESS})*"
    rf"(?:(?:用|使用)\s*[\w#+.]+\s*(?:{_CODE_POLITENESS})*)?"
    r"[寫写](?:出|個|个|一[段個个份支])?\s*"
    # Two names have a space between them, so a long word has one reading.
    r"(?:[a-z][\w#+.]*+\s+)?(?:[a-z][\w#+.]*\s*)?"
    r"(?:程式(?:[碼码])?|代[碼码]|[腳脚]本)"
    r"|^(?:please\s+)?(?:use\s+[\w#+.]+\s+to\s+)?write\s+"
    r"(?:me\s+)?(?:an?\s+)?"
    r"(?:[a-z]+\s+){0,2}(?:code|script|program)\b",
    re.IGNORECASE,
)
_EXPLICIT_FOLLOWUP_SEARCH = re.compile(
    r"(?:再|重新)\s*(?:[尋寻查]找|找(?!出)|查[詢询])"
    r"|找\s*(?:[類类]似|相似|其他|別的|别的)|搜[尋寻索]|改[找查]|[換换]找"
    r"|換個題目\s*[,，]?\s*找|\bnew\s+topic\b"
    r"|\b(?:search\s+for|look\s+for|find\s+(?:similar|other))\b",
    re.IGNORECASE,
)
_FILE_FOLLOWUP_SEARCH = re.compile(
    r"(?:^|[,;。!?])\s*(?:(?:[請请]|[幫帮]我|能不能|能否|能|可不可以|"
    r"可以|可否|想|[還还]|再|重新)\s*)*+"
    r"(?:[尋寻查]找|找(?!出)|查[詢询])"
    r"|(?:^|[,;.!?])\s*(?:(?:could|can|would)\s+you\s+|please\s+|"
    r"also\s+|again\s+)*find\s+(?!out\b|the\s+"
    r"(?:average|mean|sum|total|median|maximum|minimum)\b)",
    re.IGNORECASE,
)

_DOMESTIC = (
    *PLACE_NAMES["names"],
    *PLACE_NAMES["island"],
    *(word.replace("臺", "台") for word in PLACE_NAMES["island"]),
)
_KNOWN_PLACE = (
    rf"{CHINESE_REGIONS}|{one_of(PLACE_NAMES['main_island'])}|"
    rf"{one_of(_DOMESTIC)}(?:市|縣|县)?"
)
_PLACE = (
    _KNOWN_PLACE
    + r"|[\u4e00-\u9fff]{2}(?:市|縣|县|鄉|乡|鎮|镇|區|区|島|岛|省|州)"
)
_COUNTY_WORDS = one_of(
    name for name in COUNTY_NAMES if not name.endswith((" City", " County"))
).replace(r"\ ", r"\s+")
_ENGLISH_PLACE = re.compile(
    rf"(?:\b(?:{_COUNTY_WORDS})(?:\s+(?:city|county))?\b"
    rf"|{ROMANIZATIONS})",
    re.IGNORECASE,
)
# 除了X以外 and 除X外: the excluded text lies between the markers.
_BETWEEN = re.compile(
    r"(?:除了|除去|除開|除开|(?<![清移刪删去排扣解免剔])除)\s*"
    r"(?P<x>[^,.。;!?]{1,24}?)\s*(?:以外|之外|外)"
)
# 排除X and 不要X的: up to the end of the clause or the first 的.
_REJECT = r"(?:排除|扣除|剔除|去掉|不要(?!只)|不含|不包括|不包含|不需要)"
_AFTER = re.compile(
    rf"{_REJECT}(?!\s*、)\s*"
    rf"(?P<x>(?:(?!{_REJECT})[^,.。;!?的()（）]){{1,24}})"
)
# X以外: only a place right before the marker.
_BEFORE = re.compile(rf"(?P<x>{_PLACE})\s*(?:以外|之外)")
# 不是X的 and 不在X: only places right after the marker, ending the phrase,
# so 不是台北市政府發布的 names a publisher, not a place; 是不是 asks.
_NOT = re.compile(
    rf"(?<!是)不[是在]\s*(?:在\s*)?"
    rf"(?P<x>(?:{_PLACE})(?:\s*(?:和|跟|與|与|及|或|、)\s*(?:{_PLACE}))*)"
    r"(?=\s*(?:的|$|[,.;!?。]))"
)
_APART = r"apart\s+from"
_REJECT_EN = (
    rf"\b(?:except(?:\s+for)?|excluding|exclude|other\s+than|{_APART}"
    rf"|without|{_ENGLISH_NOT_WORD}(?:\s+in)?)\s+"
)
_ENGLISH_EXCLUSION = re.compile(
    r"\b(?:except(?:\s+for)?|excluding|exclude|other\s+than|apart\s+from"
    r"|outside(?:\s+of)?|not\s+in)\s+(?P<x>[^,.;!?]{1,40})",
    re.IGNORECASE,
)
_ENGLISH_NOT = re.compile(
    rf"\b(?P<place_list>not?|neither)\s+(?P<x>{_ENGLISH_PLACE.pattern}"
    rf"(?:\s*(?:,|\b(?:and|n?or)\b)\s*(?:{_ENGLISH_PLACE.pattern}))*)",
    re.IGNORECASE,
)
_DISTANCE_HAN = "零〇一二兩两三四五六七八九十百千"
_DISTANCE_NUMBER = rf"[+−-]?\s*(?:\d*\.\d+|\d+|[{_DISTANCE_HAN}]+)"
_DISTANCE_AMOUNT = rf"(?:{_DISTANCE_NUMBER})\s*(?:公里|公尺)"
_COORDINATE = r"[+-]?[0-9]{1,3}(?:\.[0-9]+)?"
_DECIMAL_COORDINATE = r"[+-]?[0-9]{1,3}\.[0-9]+"
_COORDINATE_PAIR = rf"{_COORDINATE}\s*[,、]\s*{_COORDINATE}"
_EN_NEARBY = r"(?a:(?<![\w-])nearby(?![\w-]))"
_SPATIAL_WORDING = re.compile(
    rf"{_TITLE_OR_QUOTE.pattern}|(?P<spatial>"
    rf"(?:(?:附近|[鄰邻]近|半[徑径]|方[圓圆])"
    rf"(?:\s*{_DISTANCE_AMOUNT}(?:\s*以?[內内])?)?"
    rf"|{_DISTANCE_AMOUNT}\s*以?[內内])\s*的?"
    rf"|{_EN_NEARBY}"
    rf"|\bnear\s+(?={_ENGLISH_PLACE.pattern})"
    r"|\b(?:within\s+|(?:a\s+)?radius\s+of\s+)"
    r"(?:[0-9]+(?:\.[0-9]+)?|[a-z]+(?:\s+[a-z]+)?)"
    r"\s*(?:km|kilomet(?:er|re)s?|met(?:er|re)s?|miles?)\b"
    r"(?:\s+(?:of|from)\b)?"
    rf"|(?:以\s*)?(?:座[標标]|[經经]緯度|coordinates?)\s*[:=]?\s*"
    rf"(?:\({_COORDINATE_PAIR}\)|{_COORDINATE_PAIR})(?:\s*[為为]中心)?"
    rf"|\({_COORDINATE_PAIR}\)|\[{_COORDINATE_PAIR}\]"
    rf"|\b(?:lat(?:itude)?|lon(?:gitude)?|lng)\b\s*[:=]?\s*{_COORDINATE}"
    rf"(?![0-9.])|(?:[南北][緯纬]|[東东西][經经])\s*{_COORDINATE}\s*度?"
    rf"|(?<![0-9.]){_DECIMAL_COORDINATE}\s*[,、]\s*{_DECIMAL_COORDINATE}"
    r"(?![0-9.]))",
    re.IGNORECASE,
)
_DISTANCE_FILLER = re.compile(
    r"(?:(?:請|请)?(?:幫我|帮我)?(?:找|尋找|寻找|搜尋|搜索|查詢|查询|改成|只要)?"
    r"\s*(?:我(?:的位置)?|這裡|这里)?\s*的?\s*(?:[資资]料集?|[數数][據据])?"
    r"|(?:(?:please|find|search for|show me|me|here|data(?:sets?)?)\b\s*)*)",
    re.IGNORECASE,
)
# Skip cues inside literal text while letting a cue outside name a quoted
# place, as in 不含「台北」.
_EXCLUSIONS = tuple(
    re.compile(rf"{_TITLE_OR_QUOTE.pattern}|{cue.pattern}", cue.flags)
    for cue in (
        _BETWEEN,
        _BEFORE,
        _AFTER,
        _NOT,
        _ENGLISH_EXCLUSION,
        _ENGLISH_NOT,
    )
)
_EDGE_FILLER = re.compile(r"^[\s的、,和與与及]+|[\s的、,和與与及]+$")
_OUTER_FILLER = re.compile(r"^[\s的、,]+|[\s的、,和與与及]+$")

# A soft preference (最好有測站經緯度, preferably with coordinates) is
# never a condition. A clause naming a format, an extension or a time may
# hold one the planner applies, so it adds no notice.
_PREFERENCE = re.compile(
    r"最好(?:是|有|能|可以|要|附|包含|包括)|\b(?:preferably|ideally)\b"
    r"|\bif\s+possible\b",
    re.IGNORECASE,
)
_CONDITION_WORDS = re.compile(
    r"(?<![a-z0-9])(?:" + "|".join(FORMATS) + r")(?![a-z0-9])"
    r"|\.[a-z0-9]|副檔名|副档名|[0-9]|年|月|日|季|週|周|天|最近|近期|今|去年"
    r"|\b(?:years?|months?|weeks?|days?|since|before|after|recent)\b",
    re.IGNORECASE,
)
_CLAUSE = re.compile(r"[^,.;!?。]+")
_SEARCH_VERB = r"(?:找|搜尋|搜索|查詢|查询)"
_RECENT_ZH = r"最近(?![鄰邻])|近期"
_LATEST_ZH = r"最新(?![穎颖])"
_LATEST_EN = r"latest|newest|most\s+recent"
_BARE_RECENCY = re.compile(rf"{_RECENT_ZH}|(?a:\brecent(?:ly)?\b)", re.I)
_LATEST = re.compile(rf"{_LATEST_ZH}|(?a:\b(?:{_LATEST_EN})\b)", re.I)
_VERSION_WORD = r"(?:版(?:本)?|snapshot|version|release)"
_HAS_VERSION_WORD = re.compile(_VERSION_WORD, re.I)
_LATEST_VERSION = re.compile(
    rf"{_LATEST_ZH}\s*的?\s*一?{_VERSION_WORD}"
    rf"|(?a:\b(?:{_LATEST_EN})\s+(?:\w+\s+)?{_VERSION_WORD}\b)",
    re.I,
)
_LATEST_VERSION_REPLY = re.compile(
    rf"(?:(?:這份|这份|這筆|这笔|那份)\s*(?:的|有)?\s*|"
    rf"(?:show me\s+)?the\s+)?(?:{_LATEST_VERSION.pattern})"
    r"(?:\s+[A-Za-z]{2,8})?\s*(?:呢|[嗎吗])?\s*[?。!]?",
    re.I,
)
_VERSION_MONTH = (
    r"(?:[上前](?:一?[個个])?月|last month|[12][0-9]{3}-[01][0-9]"
    r"|[12][0-9]{3}\s*年\s*[0-9]{1,2}\s*月)"
)
# Prefer the whole page phrase when it overlaps with two shorter cues.
_MONTH_VERSION = re.compile(
    rf"^(?:(?:那|請問|有沒有|有)\s*|(?:what|how) about\s+|"
    rf"do you have\s+)?(?:the\s+)?"
    rf"(?:(?P<month>{_VERSION_MONTH})\s*+(?:(?:['’]s|的)\s*+)?"
    rf"(?:[A-Za-z]{{2,8}}\s+)?{_VERSION_WORD}"
    rf"|{_VERSION_WORD}\s+(?:from|for)\s+(?P<from_month>{_VERSION_MONTH}))"
    r"(?:\s*+(?>也?(?:還在|還有|在|有)?同一?[頁页]"
    r"|還有|呢|[嗎吗]|please))*+"
    r"\s*+(?:[?。!]+|$)",
    re.I,
)
_VERSION_NUMBER = r"[0-9]{1,3}(?:\.[0-9]{1,3}){0,2}\.(?:[0-9]{1,3}|x|\*)"
_VERSION_SERIES = re.compile(
    rf"(?a:\b)([a-z][a-z0-9_-]{{1,30}})\s+v?({_VERSION_NUMBER})"
    r"(?![.a-z0-9])",
    re.I,
)
_VERSION_EXCLUSION = re.compile(
    r"(?:^|[,;。]\s*|[.!?]\s+|\bbut\s+)(?:不要|排除|不含|not\s+|"
    r"without\s+|excluding\s+|exclude\s+|except\s+(?:for\s+)?)"
    rf"(?:the\s+)?(?:versions?\s+)?v?({_VERSION_NUMBER})"
    r"(?=\s*(?:$|[,;.!?。]|的|版|\b(?:versions?|builds?|releases?)\b))",
    re.I,
)


_TITLED_LOOKUP = re.compile(
    rf"^(?:請|请)?(?:幫我|帮我)?(?P<lookup>{_SEARCH_VERB}\s*|我要\s*|想找\s*)?"
    rf"(?P<topic>(?P<author>[\u3400-\u9fff]{{2,8}}\s*)?"
    rf"(?:{BOOK_TITLE.pattern})"
    r"(?P<artifact>\s*的?\s*(?:[書书]目|[書书]影|目[錄录]|路[線线][圖图]|"
    r"[掃扫]描[檔档]|[圖图][層层]|[資资]料(?:集)?))?)"
    r"(?:\s*(?:在[哪那](?:[裡里]|兒|儿)?|在哪[兒儿]|有[嗎吗]|[嗎吗]))?$"
)


def _normalized(text: str):
    return unicodedata.normalize("NFKC", text)


def without_distance(text: str):
    """Strip distance and coordinate cues outside literal quotes."""
    stripped = _SPATIAL_WORDING.sub(
        lambda match: " " if match["spatial"] else match[0], text
    )
    if stripped == text:
        return text
    remaining = " ".join(stripped.split()).strip(" ,、;。.!?:")
    return "" if _DISTANCE_FILLER.fullmatch(remaining) else remaining


def bare_recency_spans(text: str):
    text = _LATEST.sub(lambda m: " " * len(m[0]), _without_quoted_text(text))
    for match in _BARE_RECENCY.finditer(text):
        yield match.span()


def resource_version(text: str):
    """Return 'latest' or a closed month operand for a resource version."""
    text = _without_quoted_text(_normalized(text)).strip()
    if not _HAS_VERSION_WORD.search(text):
        return None
    if month := _MONTH_VERSION.match(english_month_text(text)[0]):
        return month["month"] or month["from_month"]
    if _LATEST_VERSION.search(text):
        return "latest"
    return None


def resource_version_followup(text: str):
    operand = resource_version(text)
    if operand != "latest" or _LATEST_VERSION_REPLY.fullmatch(
        _normalized(text)
    ):
        return operand
    return None


@_memoize_for_turn
def excluded_versions(text: str):
    """Only a named series gives a version refusal a scope."""
    text = _without_quoted_text(_normalized(text))
    exclusions = list(_VERSION_EXCLUSION.finditer(text))
    if not exclusions:
        return None
    series = list(_VERSION_SERIES.finditer(text, 0, exclusions[0].start()))
    if len(series) != 1:
        return None
    return series[0][1].casefold(), exclusions


def version_exclusion(text: str):
    if not (found := excluded_versions(text)):
        return None
    family, exclusions = found
    versions = [match[1].casefold().split(".") for match in exclusions]

    def excludes(title: str):
        match = _VERSION_SERIES.match(_normalized(title))
        if not match or match[1].casefold() != family:
            return False
        number = match[2].split(".")
        return any(
            number[: len(version) - 1] == version[:-1]
            if version[-1] in {"x", "*"}
            else number == version
            for version in versions
        )

    return excludes


def comparison_entities(text: str):
    """Read two short literal names in a direct comparison."""
    text = _without_quoted_text(_normalized(text)).strip()
    if _FILE_FOLLOWUP_SEARCH.match(text):
        return ()
    has_cue = _COMPARISON_CUE.search(re.sub(r"好[幾几]", " ", text))
    if not has_cue and not re.search(r"比|還是|还是", text):
        return ()
    for match in _COMPARISON_PAIR.finditer(text):
        if not (has_cue or match["degree"]):
            continue
        names = match["left"], match["right"]
        keys = {re.sub(r"[\s的]", "", literal_text(name)) for name in names}
        if len(keys) == 2 and not any(
            _COMPARISON_GENERIC_NAMES.fullmatch(name)
            or _COMPARISON_CUE.search(name)
            for name in names
        ):
            return names
    return ()


def _short_comparison_name(name: str):
    for suffix in _COMPARISON_CATEGORIES:
        if name.endswith(suffix):
            short = name.removesuffix(suffix).rstrip()
            return short if len(short) >= 2 else name
    return name


def _comparison_name_forms(names: Sequence[str], allow_short_names: bool):
    full = {name: literal_text(name) for name in names}
    yield from sorted(full.items(), key=lambda item: -len(item[1]))
    if allow_short_names:
        aliases = {name: _short_comparison_name(full[name]) for name in names}
        shortened = list(aliases.values())
        for name, alias in sorted(
            aliases.items(), key=lambda item: -len(item[1])
        ):
            if alias not in full.values() and shortened.count(alias) == 1:
                yield name, alias


def matched_comparison_entities(
    names: Sequence[str], text: str, *, allow_short_names: bool = False
):
    """Match each name on its own span, preferring full names to aliases."""
    remaining = literal_text(text)
    matched = set()
    for name, form in _comparison_name_forms(names, allow_short_names):
        if name in matched:
            continue
        pattern = re.escape(form)
        if form.isascii():
            pattern = rf"(?<![a-z0-9'-]){pattern}(?![a-z0-9'-])"
        remaining, count = re.subn(pattern, "\0", remaining)
        if count:
            matched.add(name)
    return matched


def asks_direct_value(text: str):
    """Recognize a value request outside titles and approximate counts."""
    text = _without_quoted_text(_normalized(text))
    text = re.sub(r"好[幾几]", " ", text)
    return bool(_VALUE_QUESTION.search(text) or comparison_entities(text))


def announces_search(text: str):
    """Whether the words before a subject only ask for another search."""
    return bool(_EXPLICIT_FOLLOWUP_SEARCH.fullmatch(text.strip(" ,，")))


def file_count_format(text: str):
    """Return the counted format, an empty string for all files, or None."""
    text = _without_quoted_text(_normalized(text)).rstrip(" ?。")
    match = _FILE_COUNT.search(text)
    if not match or FORMAT_WORD.search(text, match.end("file")):
        return None
    return match["format"] or ("" if match["file"] else None)


def requests_file_rows(text: str):
    """Recognize a direct request to return a range of file rows."""
    text = _without_quoted_text(_normalized(text)).strip()
    return bool(
        _FILE_ROWS.match(text) and not _EXPLICIT_FOLLOWUP_SEARCH.search(text)
    )


def without_number_question(text: str):
    """Leave the words that say what the number is about."""
    return re.sub(_NUMBER_QUESTION, " ", text, flags=re.IGNORECASE)


def needs_file_rows(text: str):
    """Recognize what only the rows of a file can answer, not its text."""
    text = _without_quoted_text(_normalized(text))
    if not re.search(_AGGREGATE, text):
        text = without_number_question(text)
    return (
        requests_file_rows(text)
        or asks_direct_value(text)
        or bool(_COMPUTATION_REQUEST.match(text))
    )


def titled_lookup(query: str):
    """Recognize a complete catalogue lookup around a marked title."""
    match = _TITLED_LOOKUP.fullmatch(query.rstrip(" .!?。"))
    if match and (not match["author"] or match["artifact"] or match["lookup"]):
        return match["topic"]
    return None


def stated_rank(text: str):
    """Return the position in 第二筆 or "number 2", if only one."""
    text = _without_quoted_text(text)
    try:
        ranks = {
            _ORDINALS[word_key(match["word"])]
            if match["word"]
            else number(match["han"] or match["nth"] or match["number"])
            for match in _RESULT_RANK.finditer(text)
        }
    except (KeyError, ValueError):  # Unknown word or invalid numeral.
        return None
    plain = list(_PLAIN_RANK.finditer(text))
    if ranks:
        ranks.update(number(m["number"]) for m in plain if m["hash"])
    elif len(plain) == 1 and plain[0]["alone"] is not None:
        return number(plain[0]["number"])
    return ranks.pop() if len(ranks) == 1 else None


def requests_code(text: str):
    """Recognize direct requests to write code."""
    return bool(_CODE_REQUEST.match(_normalized(text)))


def asks_file_contents(text: str):
    """Recognize questions and computations about the files in a result."""
    text = _normalized(text)
    shown = _SHOWN_RESULT.search(text)
    text = _without_quoted_text(text).lstrip()
    if _EXPLICIT_FOLLOWUP_SEARCH.search(text):
        return False
    fields = _FILE_FIELDS.search(text)
    # A direct schema question can use 找一下 as a request for an answer.
    if fields and re.match(
        r"\s*[嗎吗呢]?\s*(?:[,;。.!?]|$)", text[fields.end() :]
    ):
        return True
    if _FILE_FOLLOWUP_SEARCH.search(text):
        return False
    if _COMPUTATION_REQUEST.match(text):
        return True
    intent = (
        _FILE_MENTION.search(text) or _VALUE_QUESTION.search(text) or fields
    )
    if _FILE_INTERIOR.search(text):
        return bool(intent or _FILE_QUESTION.search(text))
    dataset = _DATASET_REFERENCE.search(text)
    return bool(
        (shown and (intent or _STATISTIC.search(text)))
        or (dataset and (intent or _FILE_PRESENCE.match(text, dataset.end())))
    )


def asks_inside_a_file(text: str):
    """Whether a question names the inside of a file, as in 檔案裡有提到."""
    text = _without_quoted_text(_normalized(text))
    return bool(re.search(_INSIDE_A_FILE, text, re.IGNORECASE))


def _without_quoted_text(text: str):
    """Mask titles and paired quotes at their original offsets."""
    return _TITLE_OR_QUOTE.sub(lambda quote: " " * len(quote[0]), text)


def stated_foreign_places(text: str) -> tuple[str, ...]:
    """Read unsupported geographic names outside titles and era phrases."""
    return foreign_areas(_without_quoted_text(text))


def preferences(text: str):
    """Name the soft preferences that are not treated as conditions."""
    text = _normalized(text)
    found = []
    for clause in _CLAUSE.findall(text):
        match = _PREFERENCE.search(clause)
        if match and not _CONDITION_WORDS.search(clause):
            value = clause[match.end() :].lstrip(" ：:").strip()
            if not value:
                value = clause[: match.start()].rstrip(" ：:").strip()
            found.append(f"偏好{value}" if value else "偏好條件")
    return tuple(dict.fromkeys(found))


def is_value_question(text: str):
    """Whether a message asks for a value and not for datasets."""
    text = _normalized(text)
    return bool(_VALUE_QUESTION.search(text) or comparison_entities(text))


_CATALOG_USE = re.compile(
    r"^有(?:沒有)?\s*(?P<zh>[^,。!?]{2,30}?)"
    r"(?:的(?:東西|資料)|資料|數據)?\s*(?:可以|能)下載(?:嗎)?"
    r"[,。!? ]+(?:我們|我)[^,。!?]{0,12}(?:要|想)(?:做|製作|準備)"
    r"[^,。!?]{1,30}[。!?]?$"
    r"|^(?:please )?(?:find|look for)\s+(?P<en>[^,;!?]{2,90}\b"
    r"(?:data(?:sets?)?|maps?|records?|files?))\s+"
    r"(?:for|to use in) (?:my|our|a|the) (?:[a-z-]+ ){0,4}"
    r"(?:report|poster|presentation|collage|exhibit|project)[.!?]?$",
    re.I,
)


def catalog_use_subject(query: str):
    match = _CATALOG_USE.fullmatch(_normalized(query))
    return (match["zh"] or match["en"]) if match else ""

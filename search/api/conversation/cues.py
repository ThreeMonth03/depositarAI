"""Closed lexical cues for wording a search cannot apply or answer.

The patterns frame requests for scope and planning, recover literal topic
words and identify wording that needs a notice or a clarification.
"""

from dataclasses import dataclass
import re
import unicodedata

from search.api.conversation.calendar import (
    BOOK_TITLE,
    QUOTED_TITLE as _TITLE_OR_QUOTE,
    english_month_text,
    literal_interval,
    stated_record_counts,
    stated_years,
    time_wording,
    without_titles,
)
from search.api.conversation.contract import (
    NUMBER_WORD,
    format_replacement,
    stated_formats,
)
from search.api.conversation.time import (
    durations,
    relative_literals,
    time_only,
)
from search.catalog.formats import EXTENSION_FORMATS
from search.planning.conditions import FORMATS

# Question or operation wording only: a dataset request may name a statistic
# ("平均雨量資料") without asking for its value.
_AGGREGATE = (
    r"(?:平均|總和|总和|加總|加总|合計|合计|中位數|中位数|"
    r"最大值|最小值|標準差|筆數|數量|次數|比例|比率|百分比|佔比)"
)
_VALUE_QUESTION = re.compile(
    r"(?:是|為|为|有)多少|多少(?:毫米|公釐|公分|公尺|公里|公斤|公噸|度|人|個|次|元|%)"
    r"|(?:是|有)幾|幾(?:度|毫米|公釐|公分|公尺|公斤|人|個|次)"
    r"|(?:好|差|高|低|多|少)(?:還是|还是)"
    r"|(?:比較|比较|較|较|更)(?:好|佳|差|優|优|高|低|多|少|乾淨|干净|嚴重|严重)"
    r"(?=[?嗎吗呢。,]|$)"
    r"|(?:做|取|求|算|計算|计算|算出|統計|统计)(?:一下)?"
    rf"{_AGGREGATE}"
    r"|(?:平均|加總|加总)起來|(?:列出|找出|標出)(?:哪些)?(?:異常|异常)"
    r"|\bhow\s+(?:much|many)\b"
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
    "水庫 水库 測站 测站 大學 大学 國小 国小 公園 公园 "
    "河 溪 湖 縣 县 市 鄉 乡 鎮 镇 區 区 站 港"
).split()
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
_COMPARISON_GENERIC_NAMES = re.compile(
    r"[資资]料集?|[數数][據据]|[檔档]案|[結结]果|[數数]值|[這这那哪][個个些]|"
    r"[你我他她][們们]|以及|或者|而且|但是|如果|是否|什[麼么]|"
    r"a|an|the|this|that|these|those|it|they|and|or|data|datasets?|files?|"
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

_SCHOOL_GRADE = re.compile(rf"{NUMBER_WORD}\s*年\s*[級级]")

# Chinese text has no word boundary, so an extension ends at the first
# character that cannot continue it.
_EXTENSION = "(?:" + "|".join(EXTENSION_FORMATS) + ")(?![a-z0-9])"
# One result by position (第二筆, 前三筆, 第2個結果, the second result) or one
# file by name. 這份 or this data alone can still name a searchable subject.
_SHOWN_RESULT = re.compile(
    rf"(?:第|前)\s*{NUMBER_WORD}\s*筆"
    rf"|第\s*{NUMBER_WORD}\s*(?:個|个|份|項|项)\s*"
    rf"(?:結果|结果|資料集|资料集|資料|资料|檔案|档案|資源|资源|{_EXTENSION})"
    r"|\b(?:first|second|third|fourth|fifth|last|[1-9](?:st|nd|rd|th))\s+"
    r"(?:result|dataset|file|record|csv|json)s?\b"
    r"|\b(?:result|dataset|record)\s*(?:#|no\.)?\s*[1-9]\b"
    rf"|[\w-]+\.{_EXTENSION}",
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

_FILE_INTERIOR = re.compile(
    r"[裡裏里][面頭头]|(?:[檔档]案|資料集?|资料集?)的?(?:內容|内容)"
    r"|(?:[檔档]案|資料集|资料集)[內内中裡里]"
    r"|(?:資料|资料)[裡裏里]"
    r"|(?:資料|资料|數據|数据)的(?:數值|数值|欄位|栏位)"
    r"|\b(?:inside|in)\s+(?:it|(?:this|that|the)\s+(?:file|dataset))\b",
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
    r"(?:[a-z][\w#+.]*\s*){0,2}(?:程式(?:[碼码])?|代[碼码]|[腳脚]本)"
    r"|^(?:please\s+)?(?:use\s+[\w#+.]+\s+to\s+)?write\s+"
    r"(?:me\s+)?(?:an?\s+)?"
    r"(?:[a-z]+\s+){0,2}(?:code|script|program)\b",
    re.IGNORECASE,
)
_EXPLICIT_FOLLOWUP_SEARCH = re.compile(
    r"(?:再|重新)\s*(?:[尋寻查]找|找(?!出)|查[詢询])"
    r"|找\s*(?:[類类]似|相似|其他|別的|别的)|搜[尋寻索]|改[找查]|[換换]找"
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

_LANGUAGE_CONDITION = re.compile(
    r"(英文|英語|英语|中文|華語|华语|漢語|汉语|日文|日語|日语)(?:版本?)?的?\s*"
    r"(?:資料集|资料集|資料|资料|數據|数据)"
    r"|(?:語言|语言)(?:是|為|为|要|限|限定)?\s*(英文|英語|中文|華語|日文)"
    r"|(?:以|用)(英文|英語|中文|日文)(?:撰寫|撰写|寫成|写成|書寫|描述|呈現)"
    r"|\b(english|chinese|mandarin|japanese)(?:-language)?\s+"
    r"(?:datasets?|data|metadata)\b"
    r"|\b(?:datasets?|data)\s+(?:written\s+)?in\s+"
    r"(english|chinese|mandarin|japanese)\b",
    re.IGNORECASE,
)
# Only a whole topic token: "英文能力測驗" is a subject, not a condition.
_LANGUAGE_TOKEN = re.compile(
    r"(?:英文|英語|英语|中文|華語|华语|漢語|汉语|日文|日語|日语"
    r"|english|chinese|mandarin|japanese)(?:-language|版本?)?的?"
    r"(?:資料集|资料集|資料|资料|數據|数据|datasets?|data)?",
    re.IGNORECASE,
)
_DATASET_LANGUAGE_PREFIX = re.compile(
    r"^((?:請|请)?\s*(?:幫我|帮我)?\s*(?:查找|搜尋|搜索|找)\s*)"
    r"(中文|英文)的\s*(?![或和及與与且、])(?=\S)"
)

# Known Taiwanese places and regions. Never geocoded.
_KNOWN_PLACE = (
    r"(?:臺北|台北|新北|桃園|臺中|台中|臺南|台南|高雄|基隆|新竹|苗栗|彰化|南投"
    r"|雲林|嘉義|屏東|宜蘭|花蓮|臺東|台東|澎湖|金門|連江|馬祖|綠島|蘭嶼|小琉球"
    r"|臺灣|台灣)(?:市|縣|县)?"
    r"|北部|中部|南部|東部|东部|西部|離島|离岛|外島|外岛|本島|本岛"
)
_PLACE = (
    _KNOWN_PLACE
    + r"|[\u4e00-\u9fff]{2}(?:市|縣|县|鄉|乡|鎮|镇|區|区|島|岛|省|州)"
)
_ENGLISH_PLACE = re.compile(
    r"\b(?:new\s+taipei|taipei|taoyuan|taichung|tainan|kaohsiung|keelung"
    r"|hsinchu|miaoli|changhua|nantou|yunlin|chiayi|pingtung|yilan|hualien"
    r"|taitung|penghu|kinmen|matsu|lienchiang|green\s+island|orchid\s+island"
    r"|taiwan)(?:\s+(?:city|county))?\b",
    re.IGNORECASE,
)
_FOREIGN_QUALIFIER = re.compile(
    r"日本|東京|北海道|琉球|沖繩|冲绳|韓國|韩国|南韓|朝鮮|朝鲜|中國|中国|"
    r"香港|澳門|澳门|美國|美国|加拿大|英國|英国|法國|法国|德國|德国|"
    r"澳洲|澳大利亞|澳大利亚|"
    r"紐西蘭|新西兰|越南|印尼|馬來西亞|马来西亚|新加坡|菲律賓|菲律宾|"
    r"泰國|泰国|印度|歐洲|欧洲|非洲|南極|南极|"
    r"\b(?:japan|china|korea|tokyo|okinawa|hong kong|usa|united states"
    r"|germany)\b",
    re.I,
)
# 除了X以外 and 除X外: the excluded text lies between the markers.
_BETWEEN = re.compile(
    r"(?:除了|除去|除開|除开|(?<![清移刪删去排扣解免剔])除)\s*"
    r"(?P<x>[^,.。;!?]{1,24}?)\s*(?:以外|之外|外)"
)
# 排除X and 不要X的: up to the end of the clause or the first 的.
_AFTER = re.compile(
    r"(?:排除|扣除|剔除|去掉|不要|不含|不包括|不包含|不需要)\s*"
    r"(?P<x>[^,.。;!?的]{1,24})"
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
_ENGLISH_EXCLUSION = re.compile(
    r"\b(?:except(?:\s+for)?|excluding|exclude|other\s+than|apart\s+from"
    r"|outside(?:\s+of)?|not\s+in)\s+(?P<x>[^,.;!?]{1,40})",
    re.IGNORECASE,
)
_PLACE_MODIFIER = re.compile(
    r"^(?P<head>\s*(?:請\s*)?(?:(?:尋)?找|搜尋|查詢)?\s*)"
    rf"(?:不是\s*(?:{_PLACE})\s*的|除了\s*(?:{_PLACE})\s*以外的?)\s*"
)
_PLACE_CLAUSE_PATTERN = (
    r"(?:也|且|並且|但)?\s*(?:排除|不含|不要)\s*(?:{place})"
    rf"|(?:except(?: for)?|exclude|excluding)\s+{_ENGLISH_PLACE.pattern}"
)
_PLACE_CLAUSE = re.compile(
    _PLACE_CLAUSE_PATTERN.format(place=_PLACE), re.IGNORECASE
)
_PARENTHESIZED_PLACE_CLAUSE = re.compile(
    _PLACE_CLAUSE_PATTERN.format(place=_KNOWN_PLACE), re.IGNORECASE
)
_DISTANCE_NUMBER = (
    r"[+−-]?\s*(?:\d*\.\d+|\d+|[零〇一二兩两三四五六七八九十百千]+)"
)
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
    r"|\b(?:within\s+|(?:a\s+)?radius\s+of\s+)[0-9]+(?:\.[0-9]+)?"
    r"\s*(?:km|kilomet(?:er|re)s?|meters?)\b(?:\s+(?:of|from)\b)?"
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
_PLACE_EXCLUSIONS = tuple(
    (re.compile(rf"{_TITLE_OR_QUOTE.pattern}|{cue.pattern}", cue.flags), place)
    for cue, place in (
        (_BETWEEN, _PLACE),
        (_AFTER, _PLACE),
        (_BEFORE, _PLACE),
        (_NOT, _PLACE),
        (_ENGLISH_EXCLUSION, _ENGLISH_PLACE),
    )
)
_PLACE_ALTERNATIVE = re.compile(r"或|還是|还是|\b(?:or|either)\b", re.I)
# Exclusion wording left in a topic once its place is removed.
_EXCLUSION_WORDS = re.compile(
    r"除了|除去|除開|以外|之外|排除|扣除|剔除|去掉|不要|不含|不包括|不包含|不是|不在"
    r"|\b(?:except(?:\s+for)?|excluding|other\s+than|apart\s+from"
    r"|outside(?:\s+of)?|not\s+in)\b",
    re.IGNORECASE,
)
_EDGE_FILLER = re.compile(r"^[\s的、,和與与及]+|[\s的、,和與与及]+$")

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
_TOPIC_JOIN = re.compile(r"\s*(?:以及|[和與与及、])\s*")
_TOPIC_ALTERNATIVE = re.compile(r"或|還是|还是|跟|/")
_NAMED_TOPIC = re.compile(
    r"(?:研究)?主[題题]\s*(?:是|[為为]|:)\s*(.+?)(?:的(?:關係|关系))?"
)
_SEARCH_VERB = r"(?:找|搜尋|搜索|查詢|查询)"
_RECENT_ZH = r"最近(?![鄰邻])|近期"
_LATEST_ZH = r"最新(?![穎颖])"
_RECENCY_ZH = rf"{_RECENT_ZH}|{_LATEST_ZH}"
_LATEST_EN = r"latest|most\s+recent"
_RECENCY_EN = r"latest|(?:most\s+)?recent(?:ly)?"
_RECENCY = re.compile(rf"{_RECENCY_ZH}|(?a:\b(?:{_RECENCY_EN})\b)", re.I)
_BARE_RECENCY = re.compile(rf"{_RECENT_ZH}|(?a:\brecent(?:ly)?\b)", re.I)
_LATEST = re.compile(rf"{_LATEST_ZH}|(?a:\b(?:{_LATEST_EN})\b)", re.I)
_LATEST_FIRST = re.compile(
    rf"(?a:\b(?:{_LATEST_EN})\s+first\b)(?=[\s.!?。！？]*$)", re.I
)
_LATEST_ISSUE = re.compile(
    rf"{_LATEST_ZH}\s*的?\s*(?:一[期輯辑刊]|[期輯辑刊])"
    rf"|(?a:\b(?:{_LATEST_EN})\s+(?:issue|installment)\b)",
    re.I,
)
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
_MONTH_VERSION = re.compile(
    rf"^(?:(?:那|請問|有沒有|有)\s*|(?:what|how) about\s+|"
    rf"do you have\s+)?(?:the\s+)?"
    rf"(?:(?P<month>{_VERSION_MONTH})\s*(?:['’]s|的)?\s*"
    rf"(?:[A-Za-z]{{2,8}}\s+)?{_VERSION_WORD}"
    rf"|{_VERSION_WORD}\s+(?:from|for)\s+(?P<from_month>{_VERSION_MONTH}))"
    r"(?:\s*(?:也?(?:還在|還有|在|有)?同一?[頁页]|還有|呢|[嗎吗]|please))*"
    r"\s*(?:[?。!]+|$)",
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
_RECENCY_SEARCH_START = re.compile(
    rf"^(?:(?:[請请]|[幫帮]我|(?:我)?想(?:要)?|要)\s*)*"
    rf"(?:(?:找找|[尋寻]找|{_SEARCH_VERB}|查查?)\s*|"
    r"(?:please\s+)?(?:find|search for|look for|show me|give me)\s+)?"
    r"(?:the\s+)?",
    re.I,
)
_DATA_TOPIC = re.compile(
    rf"(?:(?:請|请|想)\s*)?{_SEARCH_VERB}\s*"
    r"(.+?)(?:資料集|资料集|資料|资料|數據|数据)"
)
_FILE_WORDS = re.compile(
    r"格式|副檔名|副档名|(?<![a-z0-9])\.?" + _EXTENSION, re.IGNORECASE
)
_FORMAT_FILLER = re.compile(
    r"\s+|不限|只要|限定|不要|不含|排除|但|或|以及|[、與与和跟]"
)
_DEFERRED_LOOKUP = re.compile(
    r"先.{0,12}(?:[選选][擇择]|[選选]一|[確确][認认].{0,12}哪)"
    r"|等.{0,12}(?:[選选]好|[確确][認认]|[決决]定)"
    r"|(?:還[沒没]|尚未).{0,8}(?:[選选]|[決决]定)"
    r"|不[確确]定.{0,12}哪(?:[種种個个一份本筆笔項项])"
    r"|(?:[編编][號号]|代[碼码]|型[號号]|版本).{0,8}"
    r"(?:得|要|[須须]).{0,4}[確确][認认]"
    r"|\b(?:before (?:you )?search(?:ing)?|after I (?:choose|decide)|"
    r"let me (?:choose|decide)|not sure which)\b",
    re.IGNORECASE,
)
_DOCUMENT_NOUN = (
    r"(?:dataset|data set|file|record|report|table|entry|document)"
)
_ITEM_REFERENCE = r"(?:this|that|a (?:certain|specific)|the specific)"
_KNOWN_ITEM = re.compile(
    r"[這这那某]一?[筆笔份項项本](?=\s*[\u3400-\u9fff])"
    r"|[這这那某](?:一)?[個个]\s*(?:[資资]料|[檔档]案|[報报][表告])"
    rf"|\b{_ITEM_REFERENCE}\s+{_DOCUMENT_NOUN}\b"
    rf"|\b{_ITEM_REFERENCE}\s+(?:[a-z][a-z'-]*\s+){{1,5}}{_DOCUMENT_NOUN}"
    r"\s*[,;—]?\s+(?:(?:but|and)\s+)?i\s+"
    r"(?:forgot|(?:can(?:not|['’]t)|don['’]t)\s+(?:remember|recall|know))"
    r"\s+(?:its|the)\s+(?:official\s+)?(?:title|name|identifier|id)\b",
    re.I,
)
_CREATIVE_REQUEST = re.compile(
    r"(?:[幫帮]我|[請请])\s*(?:想(?:一|幾|几)?[個个]|"
    r"[寫写](?:一|首|篇)|[設设][計计](?:一|[個个]))"
)
_OPEN_DIRECTION = re.compile(
    r"(?:你|您)?\s*(?:可不可以|可以|[請请])?\s*先\s*"
    r"(?:(?:[幫帮]我|[跟和]我一起)\s*)?"
    r"(?:想(?:想|一下)?|建[議议]|[規规][劃划]|[討讨][論论])"
    r"[^,;。!?]{0,20}?(?:哪[一幾几]?[種种類类些]|什[麼么]|怎[樣样]的)"
    r"[^,;。!?]{0,14}?(?:[資资]料集?|[數数][據据])"
    r"|\b(?:first\s+)?help me\s+(?:think(?: about)?|decide|choose|work out)"
    r"\s+(?:which|what)\s+(?:kinds?|types?|categories)\s+of\s+"
    r"(?:public\s+)?data(?:\s*sets?)?\b",
    re.IGNORECASE,
)
_RESEARCH_INTRO = re.compile(
    r"^(?:我(?:正?在|想要?|要)?(?:做)?(?:研究|探[討讨]|分析)"
    r"|我(?:正?在|想)?[寫写](?:研究)?(?:[論论]文|[報报]告)"
    r"|\b(?:i(?:['’]m| am)\s+"
    r"(?:researching|studying|looking into|doing research)"
    r"|my research (?:is )?(?:about|on))\b)",
    re.IGNORECASE,
)
_CLUE_FILLER = re.compile(
    rf"{_SEARCH_VERB}|(?:不(?:知道|清楚|記得)(?:資料集的?)?(?:正式|官方)?"
    r"(?:名稱|名称|名字|全名))|[幫帮]我|[給给]我|我(?:想|要)|"
    r"需要|想要|看看|[請请]|麻[煩烦]|謝謝|谢谢|提供|可不可以|可以|"
    r"(?:這|这|那|某)(?:一)?[些個个筆笔份項项包本]|任[何意]|"
    r"(?:資料|资料|數據|数据)(?:集|包)?|[資资]源|[檔档]案|"
    r"公[開开]|[開开]放|不限|只要|不要|排除|格式|副[檔档]名|"
    rf"{_RECENCY_ZH}|目前|其他|時間|时间|日期|年份|年度|"
    r"之前|之後|之后|以前|以後|以后|"
    r"[的了嗎吗呢吧就有是]"
    r"|\b(?:please|find|search|look|for|show|give|help|me|i|want|some|"
    r"the|that|this|any|a|an|public|data|datasets?|files?|format|thanks|"
    r"you|in|as|on|with|from|to|until|since|before|after|year|month|"
    rf"named|official|{_RECENCY_EN})\b",
    re.IGNORECASE,
)
_TOPIC_SWITCH = re.compile(
    r"^(?:不要[這这][個个]了\s*[,、。]\s*)?(?:改找|[換换]找|改查)\s*"
)
_SWITCH_CLAUSE_BREAK = re.compile(r"[,、;。!?]|\.(?![a-zA-Z0-9])")
_WITHDRAW_SUBJECT = re.compile(
    r"(?:(?:please\s+)?(?:drop|skip|forget(?: about)?|never mind"
    r"|i no longer need)\s+(?P<english>.+)"
    r"|(?:不要|別查|别查|不再查)\s*(?P<prefix>.+?)\s*了"
    r"|(?P<suffix>.+?)\s*(?:先\s*)?(?:不用了?|不要了|算了|不[查看]了))",
    re.I,
)
_EN_WITHDRAW_REPLACEMENT = (
    r"(?:(?:and|then|instead|please)\s+)*"
    r"(?:show(?: me)?|find|look for|search for|switch to)\s+"
)
_WITHDRAW_REPLACEMENT = re.compile(
    r"^(?:[請请]\s*)?(?:(?:改|[換换])\s*)?"
    r"(?:看看?|找|查[詢询]?|搜[尋寻索])\s*"
    rf"|^{_EN_WITHDRAW_REPLACEMENT}",
    re.I,
)
_WITHDRAW_SEPARATOR = re.compile(
    rf"(?P<punct>{_SWITCH_CLAUSE_BREAK.pattern})"
    rf"|\band\s+(?={_EN_WITHDRAW_REPLACEMENT})",
    re.I,
)
_WITHDRAW_REPLACEMENT_END = re.compile(r"\s+instead$|(?:就好|即可)$", re.I)
_WITHDRAW_RETENTION = re.compile(
    r"(?:\b(?:and|but|then)\s+)?"
    r"(?P<en_no>\b(?:do\s+not|don['’]t|not|never|without)\s+)?"
    r"(?:\b(?:keep|retain)(?:ing)?\s+(?:the\s+)?(?:same\s+)?"
    r"|\b(?:with\s+)?(?:the\s+)?(?:same|unchanged)\s+)"
    r"(?:filters|conditions)\s*$"
    r"|(?:[並并且也]|然[後后])?\s*"
    r"(?P<zh_no>不要|不|別|别)?\s*"
    r"(?:(?:沿用|保留|維持|维持)\s*(?:原[本有來来]|舊|旧|相同|一樣|一样|"
    r"先前的?|上次的?|剛才的?|刚才的?)?\s*(?:的\s*)?[條条]件"
    r"|[條条]件\s*(?:照[舊旧]|原[樣样]|不[變变]))"
    r"(?:\s*(?:就好|即可))?\s*$",
    re.I,
)
_RETAIN_CONDITIONS = re.compile(
    r"沿用|照[舊旧]|保留|維持|维持|不[變变]|原[樣样]"
    r"|(?:之前|先前|上次|前次|原[本先])[^,。;]{0,30}(?:一[樣样]|相同|一致)"
)
_SWITCH_CONDITION_SUFFIX = re.compile(r"\s*的?\s*(?:版本?|[資资]料(?:集)?)$")
_SWITCH_REQUEST_END = re.compile(r"\s*(?:[嗎吗吧]|即可|就好)?[\s.!?。]*$")
_VERSION_ONLY = re.compile(
    rf"(?:(?:最新|[新舊旧]|較[新舊旧]|其他|別的|别的|另(?:一[個个]?)?"
    rf"|上(?:一[個个]?)?)?\s*版本?|第\s*{NUMBER_WORD}\s*版本?"
    r"|v\d+(?:\.\d+)*\s*(?:版本?)?|\d+(?:\.\d+)+\s*版本?"
    r"|版本\s*v?\d+(?:\.\d+)*)",
    re.IGNORECASE,
)
_CLUE_WORD = re.compile(r"[\u3400-\u9fff]{2,}|[a-z][a-z0-9_-]+", re.I)
_TOPIC_UNCERTAINTY = re.compile(
    r"""[《》〈〉「」『』“”‘’"'()\[\]]|除外|而非|而是|不想|不找|不查"""
    r"|改找|改查|改搜|改成|改[為为]|換|换|算了|不要了|取消"
    r"|前面|之前|先前|剛才|刚才|上次|原本|原先|一[樣样]"
    r"|[韓韩法德俄泰越西葡義义](?:文|語|语)(?:版本?)?的?\s*"
    r"(?:資料|资料|數據|数据)"
)
_MAX_TOPIC_TERM_CHARS = 5
_HAN_TOPIC_TERM = re.compile(r"[\u3400-\u9fff]+")
_TOPIC_PLACE = re.compile(_PLACE)
_TOPIC_CONSTRAINT = re.compile(
    r"[只僅仅限不免可能語语版檔档年月日近要找給给看須须]"
    r"|登入|登[錄录]|註冊|注册|下載|下载|授[權权]|商用|商[業业]"
    r"|公[開开]|[開开]放|[免付][費费]|最新|格式|排除|除了|以[前後后]"
    r"|之[前後后]|附近|半[徑径]|方[圓圆]|公里|公尺"
    r"|必[備备]須?|指定|提供|取得|包含|含有|查[詢询]|搜[尋索]|想要"
)
_RESEARCH_RELATIONSHIP = re.compile(
    r"(?:(?:我的|我們的|我们的)?(?:論文|论文|研究|報告|报告)?主[題题]"
    r"\s*(?:是|[為为]|:)\s*|(?:我)?(?:這次|这次|主要)?"
    r"(?:想|正在|在)(?:研究|分析|探討|探讨))"
    r"(.+?)(?:(?:之間|之间)的?|的)(?:關係|关系|關聯|关联)"
)
_RELATIONSHIP_JOIN = re.compile(_TOPIC_JOIN.pattern + r"|\s*跟\s*")
_RESEARCH_PLACE_PREFIX = re.compile(
    rf"^((?:{_KNOWN_PLACE})(?:[東东西南北中]部)?)"
    r"(?:海岸|沿岸|沿海|山[區区]|港)?[的\s]*"
)
_RESEARCH_TARGET = re.compile(
    r"^(?:但|不過|不过)?\s*(?:(?:(?:這|这|本)(?:一)?"
    r"(?:[輪轮]|次|步|[階阶]段)|現在|现在)\s*)?(?:我(?:們|们)?\s*)?"
    r"(?:(?:只)?(?:需要|缺|要[補补]|先[蒐搜收]集)|"
    rf"(?:能|可)?(?:[幫帮]我)?(?:請|请|想|只|要|需|再|先)*{_SEARCH_VERB}"
    r"|想[補补]|只(?:想)?(?:看|查|研究)|(?:只|僅|仅)?要)\s*(.+)$"
)
_RESEARCH_GENERIC_CONDITION = re.compile(
    rf"(?:近|過去|过去|最近)\s*{NUMBER_WORD}\s*年"
    r"|(?:市府|政府|研究機構|研究机构)(?:公開|公开|提供)"
    r"|不(?:用|必|需|須|须)登入|免登入|(?:可|能)?(?:直接|公開|公开)?下[載载]"
    r"|採?(?:開放授權|开放授权)"
    r"|(?:公開|公开|英文|中文|原始|可取得|可使用|能取得)"
    r"|有?(?:(?:逐|每)?(?:日|月|年|時|时)|小[時时])"
    r"(?:平均|合計|合计|頻率|频率)"
    r"|(?:資料集|资料集|資料|资料|數據|数据|格式|版本)"
    r"|[\s、的且及和與与跟或嗎吗即可]"
)

# A reply waiving a pending time question: every clause is filler around a
# waiver, so the reply cannot carry another condition or an instruction.
# Each text splits into these tokens one way only; overlapping tokens would
# make a failing match backtrack exponentially.
_HEAD = (
    r"(?:我|你|您|就|那|那麼|那么|請|请|麻煩|麻烦|幫我|帮我|給我|给我|找|"
    r"反正|其實|其实|也|只要|just|please|giveme|showme)*"
)
_WAIVER = (
    r"(?:不知道|不清楚|不確定|不确定)有?(?:哪些|什麼|什么|甚麼)?"
    r"(?:年份|年|時間|时间|日期|期間|期间)?"
    r"|隨便|随便|隨意|随意|都可以|都行|都好|皆可|沒差|没差|無所謂|无所谓|不在意"
    r"|不重要|(?:沒|没)有?(?:特別|特别)?(?:限制|要求|偏好)"
    r"|(?:不限制?|不用限制?|不設限|不设限)(?:時間|时间|年份|日期|期間|期间)?"
    r"|(?:時間|时间|年份)(?:不限|都可以|隨便|随便)"
    r"|(?:任何|所有|全部)(?:的?(?:時間|时间|年份|年|日期))?"
    r"|最新|最近"
    r"|i?don['’]?t(?:know|care|mind)|doesn['’]?tmatter|nopreference"
    r"|any(?:time|years?|dates?)?|anything|whatever|all(?:years|time)"
    r"|(?:the)?(?:latest|mostrecent)"
)
_TAIL = (
    r"(?:的|資料集|资料集|資料|资料|數據|数据|一筆|那筆|那些|就好|就行|就可以|即可|"
    r"好了|吧|啦|了|喔|哦|呀|啊|耶|欸|one|data|isfine|ok)*"
)
_WAIVER_CLAUSE = re.compile(
    rf"(?:{_HEAD}(?:{_WAIVER}){_TAIL})+", re.IGNORECASE
)
# Bounds the closed grammar's backtracking; a waiver is a short reply.
MAX_WAIVER_CHARS = 64

_CLEAR_TIME = re.compile(
    r"(?:請\s*|请\s*)?(?:取消|移除|清除|去掉|不限|不限制)\s*"
    r"(?:時間|时间|年份|日期|期間|期间)(?:\s*(?:範圍|范围|條件|条件|限制))?"
    r"|(?:時間|时间|年份|日期|期間|期间)\s*(?:不限|不限制)"
    r"|(?:please\s+)?(?:remove|clear|drop)\s+(?:the\s+)?"
    r"(?:time|date|year)\s+(?:limit|range|filter|restriction)",
    re.IGNORECASE,
)

_TITLED_LOOKUP = re.compile(
    rf"^(?:請|请)?(?:幫我|帮我)?(?P<lookup>{_SEARCH_VERB}\s*|我要\s*|想找\s*)?"
    rf"(?P<topic>(?P<author>[\u3400-\u9fff]{{2,8}}\s*)?"
    rf"(?P<title>{BOOK_TITLE.pattern})"
    r"(?P<artifact>\s*的?\s*(?:[書书]目|[書书]影|目[錄录]|路[線线][圖图]|"
    r"[掃扫]描[檔档]|[圖图][層层]|[資资]料(?:集)?))?)"
    r"(?:\s*(?:在[哪那](?:[裡里]|兒|儿)?|在哪[兒儿]|有[嗎吗]|[嗎吗]))?$"
)


@dataclass(frozen=True)
class Cues:
    """Wording in one request that the search will not apply or answer."""

    value_question: bool = False
    # Asks about values inside one shown result or named file, which no
    # search can answer; see _SHOWN_RESULT.
    result_contents: bool = False
    language: tuple[str, ...] = ()
    places: tuple[str, ...] = ()
    preference: tuple[str, ...] = ()


def _normalized(text):
    return unicodedata.normalize("NFKC", text)


def without_distance(text):
    """Strip distance and coordinate cues outside literal quotes."""
    stripped = _SPATIAL_WORDING.sub(
        lambda match: " " if match["spatial"] else match[0], text
    )
    if stripped == text:
        return text
    remaining = " ".join(stripped.split()).strip(" ,、;。.!?:")
    return "" if _DISTANCE_FILLER.fullmatch(remaining) else remaining


def without_recency(topic, *, query=""):
    """Remove recency and its duration from a topic, preserving titles."""
    text = _normalized(topic)
    if not _RECENCY.search(_without_quoted_text(text)):
        return topic
    marked = titled_lookup(query, title_only=True)
    if marked and _normalized(marked[1:-1]) == text:
        return topic
    spans = [
        re.escape(part) for part in durations(text) if _RECENCY.match(part)
    ]
    cue = "|".join(
        (
            *spans,
            _LATEST_ISSUE.pattern,
            _LATEST_FIRST.pattern,
            _RECENCY.pattern,
        )
    )
    pattern = re.compile(
        rf"{_TITLE_OR_QUOTE.pattern}|(?P<recency>\s*(?:{cue})\s*的?\s*)",
        re.I,
    )
    text = pattern.sub(lambda m: " " if m["recency"] else m[0], text)
    text = _RECENCY_SEARCH_START.sub("", text.strip(), count=1)
    return text.strip(" ,、;。.!?")


def refers_to_known_item(query):
    """Recognize a reference to a particular item the user already knows."""
    return bool(_KNOWN_ITEM.search(_without_quoted_text(_normalized(query))))


def place_replacement(text):
    """Recognize a bare request to change the place in a committed search."""
    foreign = _FOREIGN_QUALIFIER.pattern
    return bool(
        re.fullmatch(rf"改(?:成|[為为])\s*(?:{_PLACE}|{foreign})", text, re.I)
        or re.fullmatch(
            rf"(?:change|switch)\s+(?:it\s+)?to\s+"
            rf"(?:{_ENGLISH_PLACE.pattern}|{foreign})",
            text,
            re.I,
        )
    )


def school_grade(query):
    """A bare school grade can name a dataset's subject."""
    text = _normalized(query).rstrip(" .!?。")
    return text if _SCHOOL_GRADE.fullmatch(text) else None


def waives_time(reply):
    """Whether a whole reply says any time is fine, and nothing else."""
    text = re.sub(r"\s+", "", _normalized(reply)).casefold()
    if not text or len(text) > MAX_WAIVER_CHARS:
        return False
    clauses = [part for part in re.split(r"[,.。、;!?~～]+", text) if part]
    return bool(clauses) and all(
        _WAIVER_CLAUSE.fullmatch(clause) for clause in clauses
    )


def latest_reply(text):
    """Recognize a closed reply asking for the newest data."""
    return waives_time(text) and bool(_LATEST.search(text))


def bare_recency_words(text):
    text = _LATEST.sub(" ", _without_quoted_text(text))
    return tuple(
        dict.fromkeys(match[0] for match in _BARE_RECENCY.finditer(text))
    )


def bare_recency(text):
    """Detect unquantified recency wording outside latest cues and titles."""
    return bool(
        _BARE_RECENCY.search(_LATEST.sub(" ", _without_quoted_text(text)))
    )


def prefers_latest(text):
    """Recognize an explicit request to rank the newest data first."""
    text = _without_quoted_text(_normalized(text)).strip()
    return (
        latest_reply(text)
        or bool(_LATEST.match(_RECENCY_SEARCH_START.sub("", text, count=1)))
        or bool(_LATEST_FIRST.search(text))
        or bool(_LATEST_ISSUE.search(text))
    )


def resource_version(text):
    """Return 'latest' or a closed month operand for a resource version."""
    text = _without_quoted_text(_normalized(text)).strip()
    if not _HAS_VERSION_WORD.search(text):
        return None
    if month := _MONTH_VERSION.match(english_month_text(text)[0]):
        return month["month"] or month["from_month"]
    if _LATEST_VERSION.search(text):
        return "latest"
    return None


def resource_version_followup(text):
    operand = resource_version(text)
    if operand != "latest" or _LATEST_VERSION_REPLY.fullmatch(
        _normalized(text)
    ):
        return operand
    return None


def version_exclusion(text):
    text = _without_quoted_text(_normalized(text))
    exclusions = list(_VERSION_EXCLUSION.finditer(text))
    if not exclusions:
        return None
    series = list(_VERSION_SERIES.finditer(text, 0, exclusions[0].start()))
    if len(series) != 1:
        return None
    family = series[0][1].casefold()
    versions = [match[1].casefold().split(".") for match in exclusions]

    def excludes(title):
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


def comparison_entities(text):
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
        if _topic_key(names[0]) != _topic_key(names[1]) and not any(
            _COMPARISON_GENERIC_NAMES.fullmatch(name)
            or _COMPARISON_CUE.search(name)
            for name in names
        ):
            return names
    return ()


def _comparison_name_key(text):
    return " ".join(_normalized(text).replace("臺", "台").casefold().split())


def _short_comparison_name(name):
    for suffix in _COMPARISON_CATEGORIES:
        if name.endswith(suffix):
            short = name.removesuffix(suffix).rstrip()
            return short if len(short) >= 2 else name
    return name


def _comparison_name_forms(names, allow_short_names):
    full = {name: _comparison_name_key(name) for name in names}
    yield from sorted(full.items(), key=lambda item: -len(item[1]))
    if allow_short_names:
        aliases = {name: _short_comparison_name(full[name]) for name in names}
        shortened = list(aliases.values())
        for name, alias in sorted(
            aliases.items(), key=lambda item: -len(item[1])
        ):
            if alias not in full.values() and shortened.count(alias) == 1:
                yield name, alias


def matched_comparison_entities(names, text, *, allow_short_names=False):
    """Match each name on its own span, preferring full names to aliases."""
    remaining = _comparison_name_key(text)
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


def asks_direct_value(text):
    """Recognize a value request outside titles and approximate counts."""
    text = _without_quoted_text(_normalized(text))
    text = re.sub(r"好[幾几]", " ", text)
    return bool(_VALUE_QUESTION.search(text) or comparison_entities(text))


def requests_file_rows(text):
    """Recognize a direct request to return a range of file rows."""
    text = _without_quoted_text(_normalized(text)).strip()
    return bool(
        _FILE_ROWS.match(text) and not _EXPLICIT_FOLLOWUP_SEARCH.search(text)
    )


def clears_time(query):
    """Recognize a whole request to remove the committed time filter."""
    return bool(_CLEAR_TIME.fullmatch(query.rstrip(" .!?。")))


def _time_cancellation(text):
    if clears_time(text):
        return True
    for period in relative_literals(text):
        head, _, tail = text.partition(period)
        if tail.startswith("的") and clears_time(head + tail[1:]):
            return True
    return False


def grounds_time_clear(query, evidence):
    """Require an explicit cancellation in an unquoted clause of this turn."""
    text = _without_quoted_text(query)
    if not evidence or evidence not in text:
        return False
    evidence = evidence.rstrip(" .!?。")
    if not _time_cancellation(evidence):
        return False
    clauses = re.split(r"[,;。!?]", text)
    return any(
        evidence in clause and _time_cancellation(clause.strip())
        for clause in clauses
    )


def titled_lookup(query, *, title_only=False):
    """Recognize a complete catalogue lookup around a marked title."""
    match = _TITLED_LOOKUP.fullmatch(query.rstrip(" .!?。"))
    if match and (not match["author"] or match["artifact"] or match["lookup"]):
        return match["title" if title_only else "topic"]
    return None


def before_final_time_clear(query):
    """Return the text before a final time cancellation, if present."""
    clauses = re.split(r"[,;。!?]+", query.rstrip(" .!?。"))
    last = re.sub(r"^(?:算了|還是|还是)\s*", "", clauses.pop().strip())
    if not clears_time(last):
        return None
    if clauses and clauses[-1].strip() == "算了":
        clauses.pop()
    return ",".join(clauses).strip()


def requests_code(text):
    """Recognize direct requests to write code."""
    return bool(_CODE_REQUEST.match(_normalized(text)))


def asks_file_contents(text):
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


def _without_quoted_text(text):
    """Mask titles and paired quotes at their original offsets."""
    return _TITLE_OR_QUOTE.sub(lambda quote: " " * len(quote[0]), text)


def excluded_places(text):
    """Places the text asks to exclude, in order of first appearance."""
    text = _normalized(text)
    found = []
    for pattern, place in _PLACE_EXCLUSIONS:
        for match in pattern.finditer(text):
            if match["x"] is not None:
                found.extend(re.findall(place, match["x"]))
    return tuple(dict.fromkeys(found))


def _place_clause_boundaries(query):
    """Find complete outer groups and separators at depth zero."""
    groups, separators = [], []
    depth = 0
    for match in re.finditer(r"[(),;]", query):
        if match[0] == "(":
            if depth == 0:
                start = match.start()
            depth += 1
        elif match[0] == ")":
            if depth == 0:
                continue
            depth -= 1
            if depth == 0:
                groups.append((start, match.end()))
        elif depth == 0:
            separators.append(match.start())
    return groups, separators


def without_independent_place_exclusion(query, places):
    """Omit one standalone exclusion and keep the rest of the turn intact."""
    if len(places) != 1:
        return None
    unquoted = _without_quoted_text(query)
    if _PLACE_ALTERNATIVE.search(unquoted):
        return None
    stripped = _PLACE_MODIFIER.sub(r"\g<head>", query, count=1)
    if stripped != query and stripped.strip():
        return stripped.strip()
    # Use the mask for boundaries and the original text for whole-clause
    # matches so a candidate cannot absorb an adjacent title.
    groups, separators = _place_clause_boundaries(unquoted)
    for start, end in groups:
        if _PARENTHESIZED_PLACE_CLAUSE.fullmatch(
            query[start + 1 : end - 1].strip()
        ):
            stripped = (query[:start] + query[end:]).strip()
            return stripped if stripped.strip(" ,;.!?。") else None
    for start, end in zip(separators, [*separators[1:], len(query)]):
        clause = query[start + 1 : end].strip(" .!?。")
        if _PLACE_CLAUSE.fullmatch(clause):
            return query[:start] + query[end:]
    return None


def _preferences(text):
    """Name the soft preferences that are not treated as conditions."""
    found = []
    for clause in _CLAUSE.findall(text):
        match = _PREFERENCE.search(clause)
        if match and not _CONDITION_WORDS.search(clause):
            value = clause[match.end() :].lstrip(" ：:").strip()
            if not value:
                value = clause[: match.start()].rstrip(" ：:").strip()
            found.append(f"偏好{value}" if value else "偏好條件")
    return tuple(dict.fromkeys(found))


def read(text):
    """Read the cues of one user text."""
    text = _normalized(text)
    value_question = bool(
        _VALUE_QUESTION.search(text) or comparison_entities(text)
    )
    return Cues(
        value_question=value_question,
        result_contents=bool(
            _SHOWN_RESULT.search(text)
            and (value_question or _STATISTIC.search(text))
        ),
        language=tuple(
            dict.fromkeys(
                next(group for group in match.groups() if group)
                for match in _LANGUAGE_CONDITION.finditer(text)
            )
        ),
        places=excluded_places(text),
        preference=_preferences(text),
    )


def _place_forms(place):
    """An excluded place with and without its suffix, in 台 and 臺."""
    base = re.sub(r"(?:市|縣|县|\s+(?:city|county))$", "", place, flags=re.I)
    forms = {place, base} if len(base) >= 2 else {place}
    forms |= {form.replace("台", "臺") for form in forms}
    forms |= {form.replace("臺", "台") for form in forms}
    return sorted(forms, key=len, reverse=True)


def _without_place_names(text, places):
    for place in places:
        for form in _place_forms(place):
            words = r"\s+".join(map(re.escape, form.split()))
            text = re.sub(words, " ", text, flags=re.IGNORECASE)
    return text


def without_places(topic, places):
    """Remove excluded places and their wording outside titles and quotes."""
    if not places:
        return topic
    parts = _TITLE_OR_QUOTE.split(topic)
    unquoted = parts[::2]
    cleaned = [_without_place_names(part, places) for part in unquoted]
    if cleaned == unquoted:
        return topic
    parts[::2] = [
        re.sub(r"\s+", " ", _EXCLUSION_WORDS.sub(" ", part))
        for part in cleaned
    ]
    return _EDGE_FILLER.sub("", "".join(parts))


def without_language(topic):
    """Drop whole topic tokens that only name a dataset language."""
    return " ".join(
        token
        for token in topic.split()
        if not _LANGUAGE_TOKEN.fullmatch(_normalized(token))
    )


def dataset_language(query):
    """Separate an explicit positive language prefix from the topic."""
    if prefix := _DATASET_LANGUAGE_PREFIX.match(query):
        code = {"中文": "zho", "英文": "eng"}[prefix[2]]
        return prefix[1] + query[prefix.end() :], code
    return query, None


def _topic_suffix(clause):
    """Recognize trailing conditions and generic requests for public data."""
    if _FILE_WORDS.search(clause):
        return not _FORMAT_FILLER.sub("", _FILE_WORDS.sub("", clause))
    if _PREFERENCE.match(clause):
        return not re.search(_SEARCH_VERB, clause)
    if target := _DATA_TOPIC.fullmatch(clause):
        return bool(
            re.fullmatch(
                rf"(?:近|過去|过去)\s*{NUMBER_WORD}\s*年\s*的?\s*(?:公開|公开)?",
                target[1],
            )
        )
    return bool(literal_interval(clause))


def defers_search(query):
    """Recognize a request to wait for the user's choice before searching."""
    return bool(
        re.search(
            r"先[問问]我|等我.{0,8}[選选挑]|[讓让]我[選选]|等.{0,8}我再[補补]充"
            r"|[選选]好.{0,4}再查"
            r"|先.{0,8}挑[選选]|let me (?:choose|decide) before you search",
            query,
            re.I,
        )
    )


def open_direction_subject(query):
    """Return the topic before an open-ended request for a data direction."""
    match = _OPEN_DIRECTION.search(query)
    if match is None or _DEFERRED_LOOKUP.search(query):
        return None
    subject = query[: match.start()].strip(" ,;:.。")
    if re.search(r"或|還是|还是|\bor\b", subject, re.IGNORECASE):
        return None
    return _RESEARCH_INTRO.sub("", subject, count=1).strip(" ,;:.。")


def searchable_clue(query):
    """Find a topic word beyond dates, file formats and search wording."""
    if (
        _DEFERRED_LOOKUP.search(query)
        or _CREATIVE_REQUEST.search(query)
        or time_only(query)
    ):
        return False
    for match, _ in reversed(stated_years(without_titles(query))):
        query = query[: match.start()] + " " + query[match.end() :]
    for phrase in relative_literals(query):
        query = query.replace(phrase, " ")
    for count in stated_record_counts(query):
        query = query.replace(count, " ")
    text = _CLUE_FILLER.sub(" ", _FILE_WORDS.sub(" ", query))
    return any(not stated_formats(word) for word in _CLUE_WORD.findall(text))


def _condition_target(target):
    target = _SWITCH_REQUEST_END.sub("", target).strip()
    operand = _SWITCH_CONDITION_SUFFIX.sub("", target).rstrip()
    if time_only(operand) or (
        not _TITLE_OR_QUOTE.search(operand)
        and format_replacement(f"改成 {operand}")
    ):
        return operand
    return target if _VERSION_ONLY.fullmatch(target) else None


def condition_switch_target(query):
    """Return a whole switch operand that names a condition or version."""
    match = _TOPIC_SWITCH.match(query)
    if match:
        return _condition_target(query[match.end() :])
    return None


@dataclass(frozen=True)
class TopicWithdrawal:
    target: str = ""
    retain_conditions: bool = False
    choice_prompt: str = ""

    def search_topic(self, proposed, previous):
        """Use a planner topic only if it comes from the replacement clause."""
        if (
            proposed
            and proposed.casefold() in self.target.casefold()
            and _withdrawal_topic_key(proposed)
            not in _withdrawal_topic_key(previous)
        ):
            return proposed
        return self.target


def _withdrawal_clauses(text, masked):
    start = 0
    for end in _WITHDRAW_SEPARATOR.finditer(masked):
        yield (
            text[start : end.start()],
            masked[start : end.start()],
            (end["punct"] == "?"),
        )
        start = end.end()
    yield text[start:], masked[start:], False


def _withdrawal_topic_key(text):
    text = _normalized(text).strip()
    if _TITLE_OR_QUOTE.fullmatch(text):
        text = text[1:-1].strip()
    return _topic_key(text)


def _withdraws_current_subject(clause, topic):
    match = _WITHDRAW_SUBJECT.fullmatch(clause.strip())
    if not match:
        return False
    named = next(item for item in match.groups() if item is not None)
    if match["english"] and re.match(r"^the\s+", named, re.I):
        named = re.sub(r"^the\s+", "", named, flags=re.I)
        topic = re.sub(r"^the\s+", "", topic, flags=re.I)
    return _withdrawal_topic_key(named) == _withdrawal_topic_key(topic)


def _withdrawal_target(clause, topic):
    clause = clause.strip()
    intro = _WITHDRAW_REPLACEMENT.match(clause)
    end = _WITHDRAW_REPLACEMENT_END.search(clause)
    if intro is None and end is None:
        return ""
    target = clause[intro.end() if intro else 0 : end.start() if end else None]
    target = target.strip()
    if (
        _withdrawal_topic_key(target) == _withdrawal_topic_key(topic)
        or _condition_target(target) is not None
        or not searchable_clue(target)
    ):
        return ""
    return target


def _read_withdrawal_tail(text, masked, topic):
    target, retain, deferred = "", False, False
    for clause, masked_clause, question in _withdrawal_clauses(text, masked):
        if question:
            continue
        if retention := _WITHDRAW_RETENTION.search(masked_clause):
            retain = not (retention["en_no"] or retention["zh_no"])
            end = retention.start()
            clause, masked_clause = clause[:end], masked_clause[:end]
        deferred = deferred or defers_search(masked_clause)
        target = target or _withdrawal_target(clause, topic)
    if deferred:
        return TopicWithdrawal(choice_prompt=text.strip())
    return TopicWithdrawal(target, retain)


def topic_withdrawal(query, topic):
    """Read a withdrawal of the current subject and its replacement."""
    if not topic:
        return None
    text = _normalized(query)
    # Keep quote offsets without letting literal titles act as instructions.
    masked = _TITLE_OR_QUOTE.sub(lambda quote: "\0" * len(quote[0]), text)
    boundary = _WITHDRAW_SEPARATOR.search(masked)
    end = boundary.start() if boundary else len(text)
    if (boundary and boundary["punct"] == "?") or not (
        _withdraws_current_subject(text[:end], topic)
    ):
        return None
    if not boundary:
        return TopicWithdrawal()
    return _read_withdrawal_tail(
        text[boundary.end() :], masked[boundary.end() :], topic
    )


def topic_switch_target(query, topic):
    """Return the explicit replacement topic apart from trailing conditions."""
    if withdrawal := topic_withdrawal(query, topic):
        return (
            (withdrawal.target or None)
            if not withdrawal.retain_conditions
            else None
        )
    match = _TOPIC_SWITCH.match(query)
    if not match:
        return None
    target = query[match.end() :]
    unquoted = _without_quoted_text(target)
    if clause_break := _SWITCH_CLAUSE_BREAK.search(unquoted):
        if _RETAIN_CONDITIONS.search(unquoted, clause_break.end()):
            return None
        target = target[: clause_break.start()]
    rest = target.replace(topic, "", 1) if topic else target
    if _condition_target(rest) is None and searchable_clue(rest):
        return target.strip()
    return None


def switches_topic(query, topic):
    """Recognize explicit topic replacements without a carry-over request."""
    return topic_switch_target(query, topic) is not None


def _subject_clause(query):
    clauses = [part.strip() for part in re.split(r"[,;.。!?]", query)]
    for index, clause in enumerate(clauses):
        if target := _NAMED_TOPIC.fullmatch(clause) or (
            _DATA_TOPIC.fullmatch(clause) if index == 0 else None
        ):
            if all(
                not tail or _topic_suffix(tail)
                for tail in clauses[index + 1 :]
            ):
                return target[1].strip()
            return ""
        if re.search(_SEARCH_VERB, clause):
            return ""
    return ""


def _coordinated_terms(query):
    phrase = _subject_clause(query)
    if (
        _TOPIC_ALTERNATIVE.search(phrase)
        or _EXCLUSION_WORDS.search(phrase)
        or _PREFERENCE.search(phrase)
        or _FILE_WORDS.search(phrase)
        or time_wording(phrase)
        or relative_literals(phrase)
    ):
        return []
    return _TOPIC_JOIN.split(phrase)


def _short_subject(term):
    return (
        2 <= len(term) <= _MAX_TOPIC_TERM_CHARS
        and _HAN_TOPIC_TERM.fullmatch(term)
        and not term.endswith("的")
        and not _TOPIC_CONSTRAINT.search(term)
        and not _LANGUAGE_TOKEN.search(term)
        and not _TOPIC_PLACE.search(term)
        and not stated_formats(term)
    )


def complete_topic(query, topic):
    """Append absent terms when the plan matches whole terms in order."""
    query = _normalized(query)
    # Inspect the full turn before any split can cut through a title or
    # separate a condition from the words that establish its meaning.
    if (
        _TITLE_OR_QUOTE.search(query)
        or _TOPIC_UNCERTAINTY.search(query)
        or _LANGUAGE_CONDITION.search(query)
        or excluded_places(query)
    ):
        return topic

    terms = _coordinated_terms(query)
    if len(terms) < 2:
        return topic
    remaining = _topic_key(_TOPIC_JOIN.sub("", topic))
    if not remaining:
        return topic
    missing = []
    for term in terms:
        key = _topic_key(term)
        if key and remaining.startswith(key):
            remaining = remaining[len(key) :]
        elif not _short_subject(term):
            return topic
        else:
            missing.append(term)
    if remaining or not missing:
        return topic
    return " ".join((topic, *missing))


def research_subjects(query, *, pending):
    """Read the subjects and locations of the current research search."""
    query = _normalized(query)
    if (
        pending
        or _TOPIC_UNCERTAINTY.search(query)
        or _TITLE_OR_QUOTE.search(query)
        or excluded_places(query)
    ):
        return ()
    clauses = [clause.strip() for clause in _CLAUSE.findall(query)]
    relations = [
        (index, match[1])
        for index, clause in enumerate(clauses)
        if (match := _RESEARCH_RELATIONSHIP.fullmatch(clause))
    ]
    if len(relations) != 1:
        return ()
    index, phrase = relations[0]
    if (
        _TOPIC_CONSTRAINT.search(phrase)
        or _LANGUAGE_TOKEN.search(phrase)
        or _FILE_WORDS.search(phrase)
        or re.search(r"或|還是|还是|/", phrase)
        or relative_literals(phrase)
    ):
        return ()
    terms = _RELATIONSHIP_JOIN.split(phrase.strip())
    if len(terms) < 2 or any(len(_topic_key(term)) < 2 for term in terms):
        return ()
    location_terms = tuple(
        part for term in terms for part in _research_location_and_subject(term)
    )
    if any(
        _narrows_research_search(clause, location_terms)
        for clause in clauses[index + 1 :]
    ):
        return ()
    return tuple(dict.fromkeys(location_terms))


def _research_location_and_subject(term):
    place = _RESEARCH_PLACE_PREFIX.match(term)
    if place and len(_topic_key(term[place.end() :])) >= 2:
        return place[1], term[place.end() :]
    return (term,)


def _narrows_research_search(clause, terms):
    if not (target := _RESEARCH_TARGET.fullmatch(clause)):
        return False
    wanted = _PREFERENCE.split(target[1], maxsplit=1)[0]
    wanted = _RESEARCH_GENERIC_CONDITION.sub("", wanted)
    wanted = _FILE_WORDS.sub("", wanted)
    if not wanted or _topic_suffix(target[1]) or literal_interval(wanted):
        return False
    subjects = (
        tuple(t for t in terms if not _RESEARCH_PLACE_PREFIX.fullmatch(t))
        or terms
    )
    return bool(missing_research_subjects(subjects, target[1]))


def missing_research_subjects(terms, topic):
    remaining = _topic_key(topic)
    # A short subject contained in a longer one still needs its own span.
    missing = set()
    for term in sorted(
        terms, key=lambda term: len(_topic_key(term)), reverse=True
    ):
        key = _topic_key(term)
        if key in remaining:
            remaining = remaining.replace(key, "\0", 1)
        else:
            missing.add(term)
    return tuple(term for term in terms if term in missing)


def complete_research_topic(topic, missing):
    """Append only missing subjects that pass the short-term constraints."""
    return " ".join(
        (topic, *(term for term in missing if _short_subject(term)))
    )


def _topic_key(text):
    return (
        re.sub(r"[\s的]", "", _normalized(text)).replace("臺", "台").casefold()
    )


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
_HISTORICAL_ERA = re.compile(
    r"(?:日治|日據|荷治|清領|明鄭)(?:時期|時代)?"
    r"|(?:清|明)(?:朝|代)|康熙|雍正|乾隆|嘉慶|道光|咸豐|同治|光緒|宣統"
    r"|\b(?:qing|ming|edo|meiji|taish[oō]|victorian)(?:[- ]era| dynasty)?\b"
    r"|\b(?:kangxi|yongzheng|qianlong|jiaqing|daoguang|xianfeng|tongzhi|"
    r"guangxu|xuantong)\b",
    re.I,
)
_STATION_UPDATE = re.compile(
    r"^(?:只(?:查|看|找|要)|改(?:看|查|找|用|成))\s*"
    r"(?P<station>[\u3400-\u9fff]{1,10}?站|[上下]游)"
    r"(?=[\s,，、。]|\d|的\d|$)"
)
_EN_SUBJECT_SWITCH = re.compile(
    r"^(?:(?:could|can|would) you |please )?(?:switch|change) to "
    r"(?P<subject>[^,.?!]+)[,.?!]"
    r"(?:\s*(?:i['’]m|i am) thinking of (?P<detail>[^,.?!]+)[,.?!])?",
    re.I,
)
_EN_AREA_NAME = re.compile(
    r"\b((?!Any )[A-Z][a-z]+(?: [A-Z][a-z]+)? (?:Island|County|City))\b"
)


def catalog_use_subject(query):
    match = _CATALOG_USE.fullmatch(_normalized(query))
    return (match["zh"] or match["en"]) if match else ""


def historical_eras(query):
    return tuple(dict.fromkeys(_HISTORICAL_ERA.findall(_normalized(query))))


def updated_object(query, previous):
    """Recover an explicitly changed object in a mixed condition edit."""
    text = _normalized(query)
    if match := _STATION_UPDATE.match(text):
        station = match["station"]
        old_station = (
            r"[上下]游"
            if station in {"上游", "下游"}
            else (r"[\u3400-\u9fff]+?站")
        )
        return " ".join((re.sub(old_station, "", previous).strip(), station))
    if match := _EN_SUBJECT_SWITCH.match(text):
        subject = match["subject"]
        if not searchable_clue(subject) or _condition_target(subject):
            return None
        area = _EN_AREA_NAME.search(previous)
        return " ".join(
            item
            for item in (area[0] if area else "", subject, match["detail"])
            if item
        )
    return None

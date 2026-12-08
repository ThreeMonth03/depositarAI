"""Closed lexical cues for wording a search cannot apply or answer.

The patterns frame requests for scope and planning, recover literal topic
words and identify wording that needs a notice or a clarification.
"""

from dataclasses import dataclass
import re
import unicodedata

from search.api.conversation.calendar import (
    BOOK_TITLE,
    literal_interval,
    states_calendar_month,
    time_wording,
)
from search.api.conversation.contract import NUMBER_WORD, stated_formats
from search.api.conversation.time import relative_literals
from search.catalog.formats import EXTENSION_FORMATS
from search.planning.predicates import FORMATS

# Question or operation wording only: a dataset request may name a statistic
# ("平均雨量資料") without asking for its value.
_VALUE_QUESTION = re.compile(
    r"(?:是|為|为|有)多少|多少(?:毫米|公釐|公分|公尺|公里|公斤|公噸|度|人|個|次|元|%)"
    r"|(?:是|有)幾|幾(?:度|毫米|公釐|公分|公尺|公斤|人|個|次)"
    r"|(?:好|差|高|低|多|少)(?:還是|还是)"
    r"|(?:比較|比较|較|较|更)(?:好|佳|差|優|优|高|低|多|少|乾淨|干净|嚴重|严重)"
    r"(?=[?嗎吗呢。,]|$)"
    r"|(?:做|取|求|算|計算|计算|算出|統計|统计)(?:一下)?"
    r"(?:平均|總和|总和|加總|加总|合計|合计|中位數|中位数|最大值|最小值|標準差)"
    r"|(?:平均|加總|加总)起來|(?:列出|找出|標出)(?:哪些)?(?:異常|异常)"
    r"|直接(?:告訴|告诉|回答|給|给)"
    r"|\bhow\s+(?:much|many)\b"
    r"|\bwhat\s+(?:is|was|were|are)\s+the\s+"
    r"(?:average|mean|total|median|maximum|minimum)\b"
    r"|\bwhich\b[^?]{0,60}\b(?:better|worse|higher|lower|cleaner)\b"
    r"|\b(?:calculate|compute)\b",
    re.IGNORECASE,
)
_DATA_WORD = r"(?:資料(?:集)?|资料(?:集)?|數據|数据)"
_DATA_REFERENCE = (
    rf"(?:(?:這些|这些|這份|这份|這個|这个|該份|该份){_DATA_WORD}"
    rf"|(?:上面|前面|剛才|刚才|先前)那(?:份|套|(?:幾|几)?[筆笔])"
    rf"(?:{_DATA_WORD})?|(?:這|这|該|该)[筆笔](?:{_DATA_WORD})?)"
)
_COUNT_OBJECT = (
    rf"(?:資料列|资料列|{_DATA_WORD}|(?:[觀观][測测]|[測测]量)?[紀記记][錄录]"
    r"|[觀观][測测](?:值|次[數数])?|[測测]量值|[讀读][值數数]|[樣样]本"
    r"|[測测]站|站[點点]|[測测][點点])"
)
_FOLLOWUP_REFERENCE = (
    rf"(?:{_DATA_REFERENCE}|其中|(?:上面|前面)(?:的{_DATA_WORD})?|"
    rf"(?:這些|这些|那些)(?:{_COUNT_OBJECT})?|"
    rf"(?:(?:上面|前面)\s*)?(?:這|这|那)(?:幾筆|几笔|批)(?:{_DATA_WORD})?|"
    rf"(?:這|这|那|該|该)(?:筆|笔|份)(?:{_DATA_WORD})?)"
)
_ZH_COUNT = (
    r"(?:大[約约]|大概|[約约])?\s*(?:一共|總共|总共|總計|总计|合計|合计)?"
    r"\s*(?:有|包含|包括|收[錄录]|[記记][錄录])?\s*(?:幾|几|多少)\s*"
    rf"(?:(?:筆|笔)(?:{_COUNT_OBJECT})?|(?:個|个|項|项|份|次)?{_COUNT_OBJECT})"
)
_OBSERVATION_SITE = r"(?:測站|测站|站點|站点|監測站|监测站|站)"
_WHICH_OBSERVATION = rf"哪(?:一)?(?:個|个)?(?:{_OBSERVATION_SITE}|天|日|月)"
_FIELD = (
    r"(?:水深|水位|氣溫|气温|水溫|水温|溫度|温度|"
    r"流量|雨量|風速|风速|測值|测值)"
)
_EXTREME = r"最(?:深|淺|浅|高|低|大|小|多|少|長|长|短|冷|熱|热)"
_ENGLISH_FIELD = (
    r"(?:depth|(?:water |air )?temperature|water level|flow(?: rate)?"
    r"|rainfall|precipitation|wind speed|(?:recorded |observed )?value)"
)
_ZH_EXTREME = (
    rf"(?:{_WHICH_OBSERVATION}(?:[測测]得|[測测]到|[記记][錄录])?的?\s*"
    rf"{_FIELD}\s*{_EXTREME}"
    rf"|(?:{_FIELD}\s*{_EXTREME}|{_EXTREME}的?\s*{_FIELD})"
    rf"(?:(?:的)?(?:是|為|为|出在|出現於|出现于)\s*{_WHICH_OBSERVATION}"
    r"|(?:是|為|为|有)?多少|(?:是|為|为)?(?:什麼|什么)))"
)
_ZH_DATA_FOLLOWUP = re.compile(
    rf"{_FOLLOWUP_REFERENCE}(?:裡面|里面|裏面|中|裡|里)?\s*,?\s*"
    rf"(?:{_ZH_COUNT}|{_ZH_EXTREME})"
)
_EN_DATA_REFERENCE = (
    r"(?:(?:this|that|the) dataset|(?:these|those) "
    r"(?:datasets|data|observations|records|measurements|readings|results|rows)"
    r"|the (?:data|results|records|datasets) above)"
)
_EN_COUNT = (
    r"how many (?:datasets|observations|measurements|records|rows|entries"
    r"|readings|samples|stations|sites)"
)
_EN_EXTREME = (
    r"(?:which (?:monitoring )?(?:station|site|day|date|record|observation)"
    r" (?:is|was|had|has|recorded|measured|saw)|what (?:is|was)) (?:the )?"
    r"(?:highest|lowest|largest|smallest|greatest|maximum|minimum) "
    rf"{_ENGLISH_FIELD}"
)
_EN_DATA_FOLLOWUP = re.compile(
    rf"(?:in|among|of) (?:{_EN_DATA_REFERENCE}|these|those),? "
    rf"(?:{_EN_COUNT}(?: are there)?|{_EN_EXTREME})"
    rf"|{_EN_COUNT}(?:(?: are(?: there)?)? in {_EN_DATA_REFERENCE}"
    rf"| (?:does|did) {_EN_DATA_REFERENCE} (?:have|contain|include|record))"
    rf"|{_EN_EXTREME} (?:in|among|of) {_EN_DATA_REFERENCE}",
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
    r"平均|總和|总和|加總|加总|合計|合计|中位數|中位数|最大值|最小值|標準差"
    r"|數值|数值|比較|比较|對比|对比|異常|异常|統計|统计|計算|计算|多少"
    r"|最高|最低|最多|最少|最大|最小"
    r"|\b(?:average|mean|sum|total|median|maximum|minimum|compare"
    r"|highest|lowest)\b",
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
# Single quotes can also be apostrophes in English words.
_TITLE_OR_QUOTE = re.compile(
    rf'({BOOK_TITLE.pattern}|「[^」]*」|『[^』]*』|“[^”]*”|"[^"]*"'
    r"|‘.*?’(?![a-zA-Z0-9])|(?<![a-zA-Z0-9])'.*?'(?![a-zA-Z0-9]))"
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
    r"(?:想|正在|在)(?:研究|分析|探討|探讨|重[畫画繪绘]|重現|重现))"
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
    r"|(?:the)?latest|mostrecent"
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
    rf"(?P<topic>(?P<author>[\u3400-\u9fff]{{2,8}}\s*)?(?:{BOOK_TITLE.pattern})"
    r"(?P<artifact>\s*的?\s*(?:[書书]目|[書书]影|目[錄录]|路[線线][圖图]|"
    r"[掃扫]描[檔档]|[圖图][層层]|[資资]料(?:集)?))?)"
    r"(?:\s*(?:在[哪那](?:[裡里]|兒|儿)?|在哪[兒儿]|有[嗎吗]|[嗎吗]))?$"
)
_COLLECTION_LOOKUP = re.compile(
    rf"(?:我)?(?:想|要|想要|請|请)?\s*{_SEARCH_VERB}\s*"
    r"(?P<topic>(?=[A-Z0-9_-]*[0-9])[A-Z][A-Z0-9_-]{2,47})\s*"
    r"(?:(?:這|这|該|该)\s*(?:包|套|份|筆|笔)\s*)?(?:資料|资料)(?:集)?"
)
_ARTIFACT_LOOKUP = re.compile(
    r"(?P<topic>[\u3400-\u9fff][\u3400-\u9fff ]{1,39}?)\s*"
    rf"{_DATA_WORD}\s*有(?:提供|發布|发布)?(?:打包的)?\s*"
    r"(?P<format>[A-Za-z0-9]{2,12})\s*"
    r"(?:(?:格式|檔案|档案|檔|档|版本)\s*)?(?:嗎|吗)"
)
_RESEARCH_SOURCE_REQUEST = re.compile(
    r"哪(?:一)?(?:份|筆|笔|些|種|种)\s*(?:資料|资料|數據|数据)(?:集)?"
    r"\s*(?:可(?:以)?用|能用|適用|适用|可(?:以)?參考|可(?:以)?参考)"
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


_UNDECIDED = (
    r"(?:尚未|還沒|还没|暫未|暂未|未|沒有|没有|沒|没)\s*"
    r"(?:決定|决定|確定|确定|選定|选定|選好|选好|想好|敲定|選|选|定)"
    r"(?:要(?:查|用|找)?)?|(?:還|还|尚)?(?:不確定|不确定|不知道|不清楚)"
)
_MONTH_DETAIL = r"(?:哪(?:一)?(?:個|个)?月(?:份)?|[幾几]月(?:份)?|月份)"
_DATA_TYPE_DETAIL = (
    rf"(?:{_DATA_WORD}(?:的)?(?:類型|类型|種類|种类)|"
    rf"哪(?:一)?(?:種|种|類|类)(?:的)?{_DATA_WORD})"
)
_MISSING_DETAIL = {
    detail: re.compile(
        rf"{field}\s*(?:我\s*)?(?:{_UNDECIDED})|(?:{_UNDECIDED})\s*{field}"
        rf"|(?:請|请)?先問我(?:想|要|應該|应该)?(?:查|找|看|用|選|选)?\s*{field}"
    )
    for detail, field in (
        ("month", _MONTH_DETAIL),
        ("data_type", _DATA_TYPE_DETAIL),
    )
}
_DETAIL_FILLER = re.compile(
    r"^(?:我\s*)?(?:(?:請|请)?先問我(?:再)?|(?:請|请)?等我[選选]好再查)?\s*"
)
_DETAIL_SEARCH = re.compile(
    rf"^(?P<action>(?:請|请|幫我|帮我|我|想|要|再|改|先|只|可以|能)*"
    rf"\s*(?:{_SEARCH_VERB}|查|下載|下载|列出|看))?\s*(?P<subject>.*?)"
    rf"\s*(?P<data>{_DATA_WORD}(?:的(?:下載|下载|格式|欄位|栏位))?|"
    r"(?:下載|下载|格式|欄位|栏位))?的?$"
)
_DETAIL_SUBJECT = re.compile(r"[\w\s-]{2,64}")
_DETAIL_SEARCH_EDIT = re.compile(
    r"(?:請|请)?(?:先[別别不]查|暫[時时]不查|等我[選选]好再查"
    r"|(?:改|換|换)查[別别]的月份)"
)
_TYPE_SELECTION = re.compile(
    r"(?:^|[,.;。])\s*(?:後來|后来|現在|现在|最後|最后|那就|那麼|那么|我)?\s*"
    r"(?:已經|已经|已|就|直接|還是|还是)?"
    r"(?:決定(?:要)?|决定(?:要)?|選(?:擇|用)?|选(?:择|用)?|指定|用|只要|只看"
    rf"|(?:改|就|直接)(?:找|查|為|为|用)|{_DATA_TYPE_DETAIL}(?:定為|定为|選|选))\s*"
    rf"(?![\s,.;。]|再|先問|先问|等|[別别]的|其他|哪|什麼|什么)"
    rf"[^,.;。!?]{{1,60}}(?:{_DATA_WORD}|[紀記记][錄录]|[觀观][測测]|影像|[報报]表)"
    r"\s*(?:即可|就好|就可以|吧)?(?=\s*[,.;。!?]|$)"
)
_MONTH_WAIVER = re.compile(r"(?:不限月份|月份不限|不限制月份|不用限定月份)")
_MONTH_SELECTION = re.compile(
    r"(?:後來|后来|現在|现在|最後|最后)?\s*(?:就|先|還是|还是)?\s*"
    r"(?:選|选|查|用|改[成為为]|決定(?:用)?|决定(?:用)?|只看|限)?\s*"
    rf"(?:{NUMBER_WORD}\s*年\s*)?{NUMBER_WORD}\s*月(?:份)?(?:就好|即可)?"
)
_PARTIAL_MONTH = re.compile(
    r"[0-9]{4}\s*年\s*(?:的\s*)?"
    r"(?:某(?:一)?(?:個|个)?月(?:份)?|"
    r"(?:尚未|還沒|还没)[選选]定的月份)"
)
_PARTIAL_RANGE = re.compile(r"某(?:一)?段(?:時間|时间|期間|期间)")
_PARTIAL_DATA_SEARCH = re.compile(
    rf"(?:請|请|我|想|要|幫我|帮我)*\s*(?:{_SEARCH_VERB}|查)\s*"
    rf"(?P<subject>[^,.;!?。]+?)\s*{_DATA_WORD}"
)
_PLACE_ONLY = re.compile(rf"(?:{_KNOWN_PLACE}|{_ENGLISH_PLACE.pattern})", re.I)
_PARTIAL_PERIOD_CLAUSE = re.compile(
    r"(?:[時时][間间]|[期時时][間间段]|月份)?\s*"
    r"(?:先用|先選|先选|想用|[為为]|限[於于])?\s*(?P<period>.+)"
)


def clarification_detail(text, topic, *, explicit=False):
    """Find a single unresolved detail in a dataset lookup or refinement."""
    text = _normalized(text)
    if explicit and _TITLE_OR_QUOTE.search(text):
        return None
    text = _without_quoted_text(text)
    missing = _unresolved_details(text)
    if len(missing) != 1:
        return None
    if _detail_search_scope(text, _topic_key(topic or ""), explicit):
        return missing[0]
    return None


def _unresolved_details(text):
    missing = []
    for detail, cue in _MISSING_DETAIL.items():
        matches = list(cue.finditer(text))
        if not matches:
            continue
        tail = text[matches[-1].end() :]
        if detail == "month":
            resolved = states_calendar_month(tail) or any(
                clears_time(part.strip())
                or _MONTH_WAIVER.fullmatch(part.strip())
                for part in _CLAUSE.findall(tail)
            )
        else:
            resolved = _TYPE_SELECTION.search(tail)
        if not resolved:
            missing.append(detail)
    return missing


def _detail_search_scope(text, topic, explicit):
    # The missing-detail wording is not itself evidence of a search request.
    for cue in _MISSING_DETAIL.values():
        text = cue.sub(" ", text)
    search = False
    for clause in _CLAUSE.findall(text):
        clause = _DETAIL_FILLER.sub("", clause.strip()).strip(" 的")
        if not clause or literal_interval(clause) or clears_time(clause):
            continue
        if _detail_lookup_clause(clause, topic, explicit=explicit):
            search = True
        elif not _detail_condition_clause(clause):
            return False
    return search or bool(topic and not explicit)


def _detail_condition_clause(clause):
    return bool(
        _DETAIL_SEARCH_EDIT.fullmatch(clause)
        or _TYPE_SELECTION.match(clause)
        or _MONTH_WAIVER.fullmatch(clause)
        or _MONTH_SELECTION.fullmatch(clause)
        or (_FILE_WORDS.search(clause) and _topic_suffix(clause))
    )


def _detail_lookup_clause(clause, topic, *, explicit):
    if topic and re.fullmatch(_DATA_REFERENCE, clause):
        return True
    if not explicit and topic and _DETAIL_SEARCH_EDIT.fullmatch(clause):
        return True
    match = _DETAIL_SEARCH.fullmatch(clause)
    if match is None:
        return False
    subject = match["subject"].strip().removesuffix("的")
    committed_subject = bool(topic) and (
        _topic_key(subject) == topic or re.fullmatch(_DATA_REFERENCE, subject)
    )
    if explicit:
        # A bare topic, file condition, or instruction to wait cannot
        # contradict either off-topic decision.
        return bool(
            committed_subject and re.match(_DATA_WORD, match["data"] or "")
        )
    return bool(
        committed_subject
        or (
            match["action"]
            and match["data"]
            and _DETAIL_SUBJECT.fullmatch(subject)
        )
    )


def partial_detail(text, reason):
    """Identify the unique missing field in an already unresolved request."""
    text = _normalized(text).strip(" .!?。")
    if reason not in (
        "missing_topic",
        "ambiguous_time",
        "unsupported_condition",
    ):
        return None
    lookup, separator, clause = text.partition(",")
    if not (match := _PARTIAL_DATA_SEARCH.fullmatch(lookup.strip())):
        return None
    subject = match["subject"].strip().removesuffix("的").strip()
    if (
        not separator
        and reason == "missing_topic"
        and _PLACE_ONLY.fullmatch(subject)
    ):
        return "topic"
    if states_calendar_month(text):
        return None
    if separator:
        part = _PARTIAL_PERIOD_CLAUSE.fullmatch(clause.strip())
        return (
            _missing_period_detail(part["period"], subject) if part else None
        )
    return _missing_period_detail(subject)


def _missing_period_detail(text, subject=None):
    for pattern, detail in (
        (_PARTIAL_MONTH, "month"),
        (_PARTIAL_RANGE, "time_range"),
    ):
        match = pattern.fullmatch(text) if subject else pattern.match(text)
        if not match:
            continue
        topic = _RESEARCH_GENERIC_CONDITION.sub(
            "", subject or text[match.end() :].strip(" 的")
        )
        if (
            _DETAIL_SUBJECT.fullmatch(topic)
            and not _PLACE_ONLY.fullmatch(topic)
            and not _topic_suffix(topic)
            and not re.fullmatch(r"(?:某一?|任意|任何)[種類种类]?", topic)
            and not time_wording(topic)
            and not _TOPIC_UNCERTAINTY.search(topic)
        ):
            return detail
    return None


def catalogue_lookup(text):
    """Read a closed title, collection identifier, or dataset file lookup."""
    if title := titled_lookup(text):
        return title, None
    text = _normalized(text).strip(" .!?。")
    if collection := _COLLECTION_LOOKUP.fullmatch(text):
        return collection["topic"], None
    artifact = _ARTIFACT_LOOKUP.fullmatch(text)
    if artifact and not time_wording(artifact["topic"]):
        if _TOPIC_UNCERTAINTY.search(artifact["topic"]):
            return None
        if formats := stated_formats(artifact["format"]):
            return artifact["topic"].strip(), next(iter(formats))
    return None


def research_source_lookup(text):
    """Use named variables when the only follow-up clause asks for sources."""
    clauses = [part.strip() for part in _CLAUSE.findall(_normalized(text))]
    if len(clauses) == 2 and _RESEARCH_SOURCE_REQUEST.fullmatch(clauses[1]):
        return " ".join(research_subjects(text, pending=None)) or None
    return None


def data_value_followup(text):
    """Recognize a complete count or extreme question about referenced data."""
    text = re.sub(r"\s+", " ", _normalized(text)).strip(" .!?。")
    text = (
        text.removesuffix("嗎").removesuffix("吗").removesuffix("呢").strip()
    )
    return bool(
        _ZH_DATA_FOLLOWUP.fullmatch(text) or _EN_DATA_FOLLOWUP.fullmatch(text)
    )


def _normalized(text):
    return unicodedata.normalize("NFKC", text)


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


def titled_lookup(query):
    """Recognize a complete catalogue lookup around a marked title."""
    match = _TITLED_LOOKUP.fullmatch(query.rstrip(" .!?。"))
    if match and (not match["author"] or match["artifact"] or match["lookup"]):
        return match["topic"]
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
        _VALUE_QUESTION.search(text) or data_value_followup(text)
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

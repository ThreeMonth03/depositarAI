"""Closed lexical cues for wording a search cannot apply or answer.

These are conservative patterns, not a natural-language parser. A cue only
adds a fixed notice or frames text for the scope gate; it never creates a
condition, resolves a place or answers a question.
"""

from dataclasses import dataclass
import re
import unicodedata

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


@dataclass(frozen=True)
class Cues:
    """Wording in one request that the search will not apply or answer."""

    value_question: bool = False


def _normalized(text):
    return unicodedata.normalize("NFKC", text)


def waives_time(reply):
    """Whether a whole reply says any time is fine, and nothing else."""
    text = re.sub(r"\s+", "", _normalized(reply)).casefold()
    if not text or len(text) > MAX_WAIVER_CHARS:
        return False
    clauses = [part for part in re.split(r"[,.。、;!?~～]+", text) if part]
    return bool(clauses) and all(
        _WAIVER_CLAUSE.fullmatch(clause) for clause in clauses
    )


def read(text):
    """Read the cues of one user text."""
    text = _normalized(text)
    return Cues(value_question=bool(_VALUE_QUESTION.search(text)))

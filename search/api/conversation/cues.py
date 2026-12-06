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


@dataclass(frozen=True)
class Cues:
    """Wording in one request that the search will not apply or answer."""

    value_question: bool = False


def _normalized(text):
    return unicodedata.normalize("NFKC", text)


def read(text):
    """Read the cues of one user text."""
    text = _normalized(text)
    return Cues(value_question=bool(_VALUE_QUESTION.search(text)))

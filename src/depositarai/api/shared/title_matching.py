"""Identify distinctive content terms in catalog titles."""

import re

HAN = r"[\u3400-\u9fff\uf900-\ufaff\U00020000-\U000323af]"
TITLE_TERM = re.compile(rf"{HAN}|[^\W_]+?(?={HAN})|[^\W_]+")
_HAN_FRAMING = re.compile(
    r"資料集|资料集|資料|资料|數據|数据|數字|信息|資訊|記錄|紀錄|记录|"
    r"清單|清单|目錄|目录|開放|开放|公開|公开|查詢|查询|統計|统计|"
    r"報告|报告|明細|明细|表格|總表|总表|列表|的|之"
)
_LATIN_FRAMING = re.compile(
    r"a|an|the|of|and|for|in|data|datasets?|open|public|records?|catalog(?:ue)?|"
    r"list|report|information|table|files?|download|search|find|show|query|"
    r"statistics|summary|details?"
)


def distinctive_title(title: str):
    """Require four content characters or two content-bearing terms."""
    terms = TITLE_TERM.findall(_HAN_FRAMING.sub(" ", title))
    han = sum(bool(re.fullmatch(HAN, term)) for term in terms)
    words = {
        term
        for term in terms
        if term.isalpha()
        and not re.fullmatch(HAN, term)
        and not _LATIN_FRAMING.fullmatch(term)
    }
    return han >= 4 or len(words) >= 2

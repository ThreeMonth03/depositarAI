"""Define overview requests, responses, and conversation notices."""

from typing import Literal, get_args

from pydantic import Field, PrivateAttr, field_validator, model_validator

from search.planning.contract import checked_query

from ..shared.schemas import StrictModel
from .notice_codes import FixedCode, coded
from .wire_types import DatasetId

# Optional v14 extension to the strict turn response.
CLARIFICATION_HEADER = "X-Depositar-Clarification"
CLARIFICATION_CAPABILITY = "1"


OverviewLanguage = Literal["zh-TW", "en"]

MAX_OVERVIEW_DATASETS = 5
MAX_OVERVIEW_SENTENCE_CHARS = 400


class OverviewRequest(StrictModel):
    """Ask for a cited overview of datasets already returned by a turn.

    The API reads metadata from its own sealed catalog. The caller supplies
    dataset IDs in card order and the positions that matched every applied
    condition.
    """

    query: str = Field(min_length=1, max_length=512)
    # The website sends the interface locale and, for a resolved follow-up,
    # the original wording. The API selects the worker's output language.
    locale: OverviewLanguage | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    submitted_query: str | None = Field(
        default=None,
        min_length=1,
        max_length=512,
        exclude_if=lambda value: value is None,
    )
    output_language: OverviewLanguage | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    catalog_manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    dataset_ids: list[DatasetId] = Field(
        min_length=1, max_length=MAX_OVERVIEW_DATASETS
    )
    # None covers requests without conditions and older callers. An empty
    # list means conditions were applied but none of these cards matched.
    confirmed_sources: list[int] | None = Field(
        default=None,
        max_length=MAX_OVERVIEW_DATASETS,
        exclude_if=lambda value: value is None,
    )

    @field_validator("query", "submitted_query")
    @classmethod
    def query_text(cls, value):
        return checked_query(value) if value is not None else None

    @field_validator("dataset_ids")
    @classmethod
    def distinct(cls, value):
        if len(set(value)) != len(value):
            raise ValueError("duplicate dataset")
        return value

    @model_validator(mode="after")
    def confirmed_sources_in_card_order(self):
        sources = self.confirmed_sources
        if sources and (
            sources != sorted(set(sources))
            or sources[0] < 1
            or sources[-1] > len(self.dataset_ids)
        ):
            raise ValueError("invalid confirmed sources")
        return self


class OverviewSentence(StrictModel):
    text: str = Field(min_length=1, max_length=MAX_OVERVIEW_SENTENCE_CHARS)
    # 1-based positions in OverviewRequest.dataset_ids.
    sources: list[int] = Field(min_length=1, max_length=3)

    @field_validator("sources")
    @classmethod
    def ordered_sources(cls, value):
        if value != sorted(set(value)) or not all(
            type(i) is int and 1 <= i <= MAX_OVERVIEW_DATASETS for i in value
        ):
            raise ValueError("invalid sources")
        return value


class OverviewResponse(StrictModel):
    _stage_trace: dict | None = PrivateAttr(default=None)
    status: Literal["ok", "none", "unavailable"]
    sentences: list[OverviewSentence] = Field(max_length=3)
    revision: str
    timing_ms: dict[str, float] = Field(default_factory=dict)

    @model_validator(mode="after")
    def sentences_need_ok(self):
        if (self.status == "ok") != bool(self.sentences):
            raise ValueError("overview status disagrees with sentences")
        return self


UNAVAILABLE = "搜尋暫時無法完成。請稍後重試，本輪條件未變更。"


_MESSAGE_TEXT = {
    "degraded": (
        "目前搜尋人數較多，本輪以原文搜尋。"
        "這則訊息中的條件未套用，也未產生 AI 摘要。"
    ),
    "plan_unavailable": (
        "本輪以原文搜尋。這則訊息中的條件未套用，也未產生 AI 摘要。"
    ),
    "lunar_time_unapplied": (
        "未套用農曆日期篩選。若要限定期間，請輸入國曆日期或起訖範圍。"
    ),
    "ambiguous_time": (
        "想限定哪段時間？可輸入年份、日期範圍，或回覆「不限時間」。"
    ),
    "time_unapplied": "未套用時間條件，也未依新舊排序。",
    "missing_topic": "想找哪一類資料集？例如河川水質或氣候觀測。",
    "direction_topic": "想從哪個主題開始找資料？",
    "direction_narrow": "先搜尋你的研究主題。你可以再指定想深入的方向。",
    "unsupported_condition": (
        "目前無法依這個條件篩選。要改用資料涵蓋期間、格式或副檔名嗎？"
    ),
    "update_date_unsupported": ("日期可依資料涵蓋期間篩選。想查哪段期間？"),
    "previous_conditions": (
        "要把條件改成什麼？請直接寫出日期或格式，例如「改成 CSV」。"
    ),
    "option_reference": (
        "要採用哪個條件？請直接寫出日期或選項，例如「西元 2023 年」。"
    ),
    "format_conflict": "要保留還是排除這個格式或副檔名？",
    "format_not_stated": (
        "要找或排除哪種檔案格式？請直接寫出，例如 CSV 或 PDF。"
    ),
    "format_limit": "每組最多四種格式。要保留哪幾種？",
    "format_parse_limit": "格式條件太多。請縮短描述並列出需要的格式。",
    "time_not_stated": "想限定哪段時間？請直接寫出年份或起訖日期。",
    "time_clear_not_stated": "要保留原本的時間條件，還是取消時間限制？",
    "time_edit_unapplied": "未套用新的時間條件。仍沿用原本的期間。",
    "extension_not_stated": (
        "要找或排除哪個副檔名？請寫出名稱，例如「.abc123」。"
    ),
    "condition_alternatives": "各組條件需分開搜尋。要先查哪一組？",
    "paired_conditions": "目前一次只能用一組條件。",
    "year_exclusion": (
        "時間一次只能設一段連續區間，無法排除單一年份；"
        "涵蓋 {year} 年的資料仍可能出現。"
    ),
    "location_not_supported": "要用哪個地名搜尋？目前未提供附近或距離篩選。",
    "language_unapplied": "目前不支援依語言篩選，結果可能包含其他語言。",
    "place_exclusion_unapplied": "目前不支援排除地點，結果可能包含這些地點。",
    "preference_unapplied": "偏好未作為篩選條件，可在資料集頁面確認。",
    "no_preferred_area_match": "沒有結果可確認涵蓋優先指定的地區。",
    "value_not_answered": (
        "相關資料集可能含有你要的數據，可開啟資料集頁面查閱原始數值。"
    ),
    "file_contents_unavailable": (
        "我無法讀取檔案內容或計算檔案中的數值。可開啟資料集查看原始檔案。"
    ),
    "direct_value_unavailable": "我無法直接回答或比較數值。",
    "recency_order": (
        "同一關聯程度內，依資料涵蓋的最新日期排序。"
        "缺少涵蓋日期時用最後更新日期，沒有日期的資料集排在後面。"
    ),
    "followup_not_answered": (
        "我沒辦法直接回答這個問題。已重新搜尋目前的主題，"
        "可開啟資料集查看內容與欄位。"
    ),
    "followup_not_answered_en": (
        "I can't answer this question directly. I searched the current "
        "topic again. You can open the datasets to check their contents "
        "and fields."
    ),
    "result_contents": (
        "數值需從原始檔案取得。想找哪類數據？例如各測站的水質監測資料。"
    ),
    "off_topic": "請描述你想找的公開資料集。",
    "unsafe": "無法處理這個要求。請描述你想找的公開資料集。",
}


def _message_notice(key, text):
    if key == "followup_not_answered_en":
        return coded("followup_not_answered", text)
    if key in get_args(FixedCode):
        return coded(key, text)
    return coded("clarification", text, kind=key)


MESSAGES = {
    key: _message_notice(key, text) for key, text in _MESSAGE_TEXT.items()
}

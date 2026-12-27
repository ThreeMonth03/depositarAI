"""Define overview requests, responses, and conversation notices."""

from typing import Literal, get_args

from pydantic import Field, PrivateAttr, field_validator, model_validator

from depositarai.api.shared.schemas import OMITTED, StrictModel
from depositarai.api.shared.stage_contract import OverviewDecision
from depositarai.api.shared.stages import MAX_OVERVIEW_INPUTS
from depositarai.catalog import spatial
from depositarai.ckan_ids import UUID_PATTERN
from depositarai.site import BUILT_IN, SITE

from .notice_codes import FixedCode, coded
from .types import DatasetId, InterfaceLocale, checked_optional_query

OverviewLanguage = InterfaceLocale

MAX_OVERVIEW_DATASETS = MAX_OVERVIEW_INPUTS
MAX_OVERVIEW_SENTENCE_CHARS = 400


class OverviewRequest(StrictModel):
    """Ask for a cited overview of datasets already returned by a turn.

    The API reads metadata from its own sealed catalog. The caller supplies
    dataset IDs in card order and the positions that matched every applied
    condition.
    """

    query: str
    # The website sends the interface locale and, for a resolved follow-up,
    # the original wording. The API selects the worker's output language.
    locale: OverviewLanguage | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    submitted_query: str | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    output_language: OverviewLanguage | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    # The subject of a follow-up omits its applied place.
    place: str | None = Field(
        default=None,
        pattern=r"^(?:county|near|prefer):[0-9]{5}(?:[0-9]{3})?$",
        exclude_if=lambda value: value is None,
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

    query_text = field_validator("query", "submitted_query")(
        checked_optional_query
    )

    @field_validator("place")
    @classmethod
    def known_place(cls, value: str | None):
        if value and value.partition(":")[2] not in spatial.areas():
            raise ValueError("unknown administrative area")
        return value

    @field_validator("dataset_ids")
    @classmethod
    def distinct(cls, value: list[DatasetId]):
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


SourceField = Literal[
    "title",
    "description",
    "publisher",
    "period",
    "place",
    "format",
    "filename",
    "column",
    "excerpt",
]


class OverviewSentence(StrictModel):
    text: str = Field(min_length=1, max_length=MAX_OVERVIEW_SENTENCE_CHARS)
    # 1-based positions in OverviewRequest.dataset_ids.
    sources: list[int] = Field(min_length=1, max_length=3)

    field: SourceField | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    resource_id: str | None = Field(
        default=None,
        pattern=rf"^{UUID_PATTERN}$",
        exclude_if=lambda value: value is None,
    )

    @model_validator(mode="after")
    def field_needs_one_source(self):
        if self.field is not None and len(self.sources) != 1:
            raise ValueError("a field needs one source")
        if self.resource_id is not None and self.field not in {
            "filename",
            "column",
            "excerpt",
        }:
            raise ValueError("a resource needs a preview field")
        return self

    @field_validator("sources")
    @classmethod
    def ordered_sources(cls, value: list[int]):
        if value != sorted(set(value)) or not all(
            type(i) is int and 1 <= i <= MAX_OVERVIEW_DATASETS for i in value
        ):
            raise ValueError("invalid sources")
        return value


OVERVIEW_COUNTS_HEADER = "X-Depositar-Overview-Counts"
_SENTENCE_REASONS = frozenset(get_args(OverviewDecision))


def sentence_counts(value: object):
    """Accept only bounded counts from the optional internal header."""
    if not isinstance(value, dict) or not value.keys() <= _SENTENCE_REASONS:
        return None
    if not all(type(n) is int and 0 < n <= 65535 for n in value.values()):
        return None
    return value


class OverviewContent(StrictModel):
    status: Literal["ok", "none", "unavailable"]
    sentences: list[OverviewSentence] = Field(max_length=3)

    @model_validator(mode="after")
    def sentences_need_ok(self):
        if (self.status == "ok") != bool(self.sentences):
            raise ValueError("overview status disagrees with sentences")
        return self


class OverviewResponse(OverviewContent):
    output_language: OverviewLanguage | None = OMITTED
    _sentence_counts: dict[str, int] | None = PrivateAttr(default=None)
    _stage_trace: dict | None = PrivateAttr(default=None)
    revision: str
    timing_ms: dict[str, float] = Field(default_factory=dict)

    @property
    def counts(self):
        return self._sentence_counts


UNAVAILABLE = "搜尋暫時無法完成。請稍後再試，搜尋條件沒有改變。"


_MESSAGE_TEXT = {
    "degraded": (
        "目前搜尋人數較多，這次直接以你輸入的文字搜尋，"
        "沒有套用訊息中的條件，也沒有 AI 摘要。"
        "如需篩選，請使用條件列。"
    ),
    "plan_unavailable": (
        "這次直接以你輸入的文字搜尋，沒有套用訊息中的條件，也沒有 AI 摘要。"
        "如需篩選，請使用條件列。"
    ),
    "lunar_time_unapplied": (
        "沒有依農曆日期篩選。若要限定期間，請輸入國曆日期或起訖範圍。"
    ),
    "missing_topic": "想找哪一類資料集？例如河川水質或氣候觀測。",
    "place_exclusion_unapplied": "目前無法排除地區，結果可能包含這些地區。",
    "preference_unapplied": "你的偏好沒有當成篩選條件，請在資料集頁面確認。",
    "no_preferred_area_match": "沒有結果可確認涵蓋優先指定的地區。",
    "search_unchanged": (
        "這次輸入沒有改變搜尋，主題和條件都和剛才一樣。"
        "想找別的主題，請按「新搜尋」再輸入。"
    ),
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
    "off_topic": (
        "這次沒有搜尋，因為這看起來不像在找資料。"
        "如果你需要資料，請寫出主題，例如「河川水質」。"
    ),
    "unsafe": (
        "這次沒有搜尋，因為網站無法處理這個要求。"
        "如果你需要這方面的公開資料，請寫出主題，例如「交通事故」。"
    ),
    # The website shows more numbers; see "helpLines" in its two locales.
    "distress": (
        "聽起來你現在很難受。你不必一個人撐著，"
        "可以撥打 1925 安心專線，24 小時都有人願意聽你說。"
        if SITE.address == BUILT_IN.address
        else "如果你現在有危險，請撥打當地的緊急電話。"
    ),
}


MESSAGES = {
    key: coded(key, text) if key in get_args(FixedCode) else text
    for key, text in _MESSAGE_TEXT.items()
}

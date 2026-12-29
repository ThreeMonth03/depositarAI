"""A place in the summary needs evidence from the cited dataset."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from depositarai import site
from depositarai.api.conversation.overview import ask as overview
from depositarai.api.conversation.overview import (
    rendering,
)
from depositarai.api.conversation.overview.evidence import dataset_input
from tests.support.dataset_fixtures import (
    IDS,
)
from tests.support.overview_fixtures import (
    conditions,
    dataset,
    document,
    draft,
    shown,
    text,
)


@pytest.mark.parametrize(
    ("publisher", "claim", "attribution"),
    [
        (
            "Tamsui District Office",
            "records rainfall in Tamsui District",
            "lists surveys from Tamsui District Office",
        ),
        ("淡水區公所", "記錄在淡水區採樣的雨量", "資料來自淡水區公所"),
        ("淡水區公所", "記錄淡水區的雨量", "資料來自淡水區公所"),
        ("淡水區公所", "記錄淡水區境內雨量", "資料來自淡水區公所"),
        (
            "Tamsui District Office",
            "rainfall for Tamsui District",
            "published by the Tamsui District Office",
        ),
        (
            "Tamsui District Office",
            "records Tamsui District rainfall",
            "published by the Tamsui District Office",
        ),
    ],
    ids=[
        "in-district",
        "zh-sampled",
        "zh-district",
        "zh-within",
        "for-district",
        "district-rainfall",
    ],
)
@pytest.mark.parametrize(
    ("support", "kept", "field"),
    [
        pytest.param("publisher", False, None, id="publisher-only"),
        pytest.param("description", True, "description", id="description"),
        pytest.param("inferred_region", True, None, id="inferred-region"),
        pytest.param("file_coordinates", False, None, id="file-coordinates"),
    ],
)
def test_a_publisher_does_not_locate_observations(
    publisher: str,
    claim: str,
    attribution: str,
    support: str,
    kept: bool,
    field: str | None,
):
    english = claim.isascii()
    notes = claim if support == "description" else ""
    facts = conditions(None, None)
    if support in {"inferred_region", "file_coordinates"}:
        facts["extent"] = {"provenance": support, "codes": ["65000100"]}
    record = dataset_input(
        1,
        document(
            IDS[0],
            title="Weather",
            notes=notes,
            organization_title=publisher,
        ),
        facts,
    )
    [item] = shown(draft(1, claim), datasets=[record], english=english)
    assert (claim in item["text"]) == kept, item
    assert item.get("field") == field, item
    [item] = shown(draft(1, attribution), datasets=[record], english=english)
    assert attribution in item["text"]
    if support == "publisher":
        assert item["field"] == "publisher"


def test_place_outside_the_card_still_passes_without_a_field():
    for length, expected in ((700, "description"), (2100, None)):
        record = dataset_input(
            1,
            document(IDS[0], notes="魚" * length + "。嘉義市"),
            conditions(None, None),
        )
        [item] = shown(draft(1, "收錄嘉義市雨量"), datasets=[record])
        assert "嘉義市" in item["text"]
        assert item.get("field") == expected


@pytest.mark.parametrize("query", ["找淡水區潮位", "tides in Tamsui District"])
def test_an_unknown_town_cannot_be_a_full_match(query):
    record = dataset_input(
        1, document("a"), conditions(None, None), place="county:65000100"
    )
    [item] = shown(
        draft(1, "records tides" if query.isascii() else "收錄潮位"),
        datasets=[record],
        request=query,
        english=query.isascii(),
    )
    assert ("partly" if query.isascii() else "部分") in item["text"]


@pytest.mark.parametrize(
    ("description", "claim"),
    [
        ("大安區", "記錄臺灣北部的雨量"),
        ("大安區", "records rainfall in northern Taiwan"),
        ("臺北市、臺中市、大安區", "記錄臺北市大安區雨量"),
        ("臺北市、宜蘭縣、大安區", "記錄臺北市大安區雨量"),
        ("臺北市、基隆市、中山區", "記錄臺北市中山區雨量"),
        ("大安區", "記錄臺北市雨量"),
    ],
)
def test_a_shared_district_needs_unambiguous_evidence(description, claim):
    result = text(
        claim, claim.isascii(), claim, title="Tides", description=description
    )
    assert claim not in result


def test_a_county_does_not_resolve_an_ambiguous_river_across_fields():
    words = "記錄臺北市大安河雨量"
    assert words not in text(words, title="臺北市", description="大安河")


def test_a_denial_of_a_place_needs_no_positive_evidence():
    words = "記錄嘉義市雨量，未提及臺南市"
    assert words in text(words, title="雨量", description="嘉義市")


def test_a_county_on_a_multi_county_card_can_support_a_place():
    facts = conditions(None, None)
    facts["extent"] = {
        "provenance": "inferred_region",
        "codes": ["10008070", "67000010"],
    }
    record = dataset_input(1, document("a"), facts, place="county:65000100")
    words = "收錄南投縣雨量"
    [item] = shown(draft(1, words), datasets=[record])
    assert words in item["text"] and item["field"] == "place"
    assert "部分" in item["text"]
    words = "收錄中部雨量"
    [item] = shown(draft(1, words), datasets=[record])
    assert words not in item["text"]


def test_a_town_at_the_end_of_a_publisher_name_keeps_its_source():
    record = dataset(organization="Tamsui District")
    claim = "published by Tamsui District"
    [item] = shown(draft(1, claim), datasets=[record], english=True)
    assert claim in item["text"]
    assert item["field"] == "publisher"


class PlaceTests(unittest.TestCase):
    def test_a_question_cannot_supply_a_place(self):
        for title, query, words in (
            ("Upper reach fish survey", "嘉義", "收錄嘉義上游河段魚類調查"),
            ("Water in Lugu", "坪林", "記錄坪林溪流域水溫"),
            ("溪流", "Taoyuan", "lists ponds in Taoyuan"),
            ("溪流", "新竹", "記錄水溫，另列新竹測站"),
            ("新北市", "Taipei", "covers roads in Taipei"),
            ("嘉義市", "嘉義縣", "記錄嘉義縣水位"),
            ("南投縣", "鹿谷鄉", "收錄鹿谷鄉水溫"),
            ("水位", "日月潭", "記錄日月潭水位"),
            ("水位", "北勢溪", "記錄北勢溪的水位"),
            ("鹿谷鄉", "坪林里", "記錄坪林里的水位"),
            ("日月潭", "鹿谷鄉", "收錄鹿谷鄉的雨量"),
            ("嘉義市", "嘉義縣", "收錄嘉義縣的降雨"),
            ("新店溪", "新店區", "收錄新店區的水質"),
            ("街道", "大安區", "列出大安區街道"),
            ("雨量", "臺北市", "記錄台北市雨量"),
            ("雨量", "Chiayi", "lists rainfall in chiayi"),
        ):
            with self.subTest(words=words):
                record = dataset(title, description="", formats=["CSV"])
                items, counts = overview.checked_sentences(
                    [draft(1, words)], [record], query, english=words.isascii()
                )
                expected = rendering.sentence(
                    record, None, query, english=words.isascii()
                )
                self.assertEqual(items, [{"text": expected, "sources": [1]}])
                self.assertEqual(counts["metadata_fallback"], 1)
                self.assertEqual(counts["invalid_text"], 1)

    def test_the_record_can_name_a_place_in_either_language(self):
        for title, words in (
            ("花蓮水位", "records levels in Hualien"),
            ("Water in Yilan", "記錄宜蘭水位"),
            ("阿里山鄉", "lists birds in Chiayi County"),
            ("坪林區", "收錄新北市水質"),
            ("鹿谷水位", "收錄南投水位"),
            ("日月潭", "records levels in Nantou"),
            ("秀峰村", "收錄鹿谷鄉的水質"),
            ("日月潭", "收錄中部水位"),
            ("鹿谷鄉", "records levels in central Taiwan"),
            ("新北市", "covers roads in New Taipei City"),
            ("新北市坪林區", "記錄坪林水位"),
            ("臺北市大安區", "收錄台北市水質"),
            ("嘉義縣", "records rainfall in Chiayi"),
            ("北勢溪", "記錄北勢溪水位"),
        ):
            with self.subTest(words=words):
                self.assertIn(
                    words,
                    text(words, words.isascii(), title=title, description=""),
                )

    def test_places_in_the_model_input_files_support_a_summary(self):
        files = (
            {
                "name": "表",
                "format": "CSV",
                "columns": ["臺南市雨量"],
                "excerpt": "",
            },
            {
                "name": "文",
                "format": "PDF",
                "columns": [],
                "excerpt": "新竹市雨量",
            },
        )
        record = dataset_input(
            1,
            document(IDS[0], resource_context=files),
            conditions(None, None),
        )
        for words in ("收錄臺南市雨量", "收錄新竹市雨量"):
            with self.subTest(words=words):
                [item] = shown(draft(1, words), datasets=[record])
                self.assertIn(words, item["text"])

    def test_bare_town_stems_can_be_ordinary_words(self):
        for words in (
            "記錄稻田中的青蛙種類",
            "記錄山上的植物種類",
            "收錄繁殖成功的巢位",
            "收錄獅子的叫聲",
            "記錄鹿谷茶園水位",
        ):
            with self.subTest(words=words):
                self.assertIn(words, text(words, title="調查", description=""))

    def test_a_name_is_not_always_a_location(self):
        for query, words in (
            ("大安", "收錄大安森林公園的樹種"),
            ("中山", "列出中山大學校友"),
            ("信義", "討論信義與誠實"),
            ("和平", "記錄和平談判"),
            ("和平", "討論和平"),
            ("信義", "討論信義"),
            ("太平", "描述太平盛世"),
            ("Central Bank", "tracks the Central Bank rate"),
            ("Chiayi", "doesn't name Chiayi"),
            ("嘉義", "未提及嘉義"),
            ("巴黎", "記錄巴黎人口"),
            ("日本東部", "記錄日本東部人口"),
            ("Paris", "lists residents of Paris"),
        ):
            with self.subTest(words=words):
                self.assertIn(words, text(words, words.isascii(), query))

    def test_the_river_name_keeps_its_source_in_both_languages(self):
        for title, words in (
            ("淡水河水質監測", "records dissolved oxygen in the Tamsui River"),
            ("Tamsui River monitoring", "記錄淡水河的水質"),
            ("Danshui River monitoring", "記錄淡水河的水質"),
        ):
            with self.subTest(title=title):
                [item] = shown(
                    draft(1, words),
                    datasets=[dataset(title, description="")],
                    english=words.isascii(),
                )
                self.assertIn(words, item["text"])
                self.assertEqual("title", item["field"])

    def test_a_single_county_can_disambiguate_a_district_across_fields(self):
        for title, description in (
            ("中山區行道樹", "臺北市"),
            ("臺北市行道樹", "中山區"),
        ):
            for join in ("", " ", "的", " 的 "):
                words = f"記錄臺北市{join}中山區的行道樹種"
                with self.subTest(title=title, join=join):
                    [item] = shown(
                        draft(1, words),
                        datasets=[dataset(title, description=description)],
                    )
                    self.assertIn(words, item["text"])
                    self.assertNotIn("field", item)

    def test_a_city_qualifies_only_its_own_district(self):
        for other, city in (("臺北市", "臺中市"), ("臺中市", "臺北市")):
            for join in ("", " ", "的", " 的 "):
                for source_join in ("", " ", "的"):
                    title = f"{other}和{city}{source_join}大安區"
                    words = f"記錄{other}{join}大安區的水質"
                    with self.subTest(title=title, words=words):
                        self.assertNotIn(
                            words, text(words, title=title, description="")
                        )
                        right = f"記錄{city}{join}大安區的水質"
                        self.assertIn(
                            right, text(right, title=title, description="")
                        )

    def test_a_feature_or_a_different_district_cannot_locate_a_town(self):
        for title, words in (
            ("新北市淡水河水質", "記錄淡水區的水質"),
            ("Tamsui River", "records water in Tamsui District"),
            ("淡水河水質", "records water in Tamsui Creek"),
            ("淡水河水質", "records water in Xindian River"),
            ("淡水區水質", "records water in Tamsui River"),
            ("臺北市和臺中市大安區", "記錄臺北市大安區的水質"),
            ("新北市水質", "records water in Tamsui"),
            ("新北市水質", "記錄新北市淡水區的水質"),
        ):
            with self.subTest(title=title):
                result = text(
                    words, words.isascii(), words, title=title, description=""
                )
                self.assertNotIn(words, result)
        self.assertIn(
            "記錄淡水河的水質",
            text("記錄淡水河的水質", title="淡水河水質"),
        )

    def test_only_the_cited_record_supplies_a_place(self):
        records = [dataset("魚類"), dataset("嘉義縣河川")]
        [item] = shown(
            draft(1, "記錄嘉義魚類"), datasets=records, request="嘉義"
        )
        self.assertEqual(item["text"], "〈魚類〉。")

    def test_another_catalog_keeps_its_own_names(self):
        other = SimpleNamespace(address="example.org")
        with patch.object(site, "SITE", other):
            words = "lists residents of Taipei"
            self.assertIn(words, text(words, True, "Taipei"))

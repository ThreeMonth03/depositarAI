"""Which field of the cited dataset supports the words on the page."""

import unittest

import pytest

from depositarai.api.conversation.overview import ask as overview
from depositarai.api.conversation.overview.evidence import dataset_input
from depositarai.api.conversation.wire.public_replies import (
    OverviewSentence,
)
from tests.support.dataset_fixtures import (
    IDS,
)
from tests.support.overview_fixtures import (
    conditions,
    dataset,
    document,
    draft,
    shown,
)

FILES = [{"name": "river 81", "format": "CSV", "columns": ["Kappa"]}]


@pytest.mark.parametrize(
    ("field", "words", "facts", "expected"),
    [
        pytest.param(
            "title", "收錄 12 筆", {"title": "12 筆"}, "收錄 12 筆", id="title"
        ),
        pytest.param(
            "description",
            "收錄 5 km 的紀錄",
            {"title": "5 筆", "description": "範圍 5 km"},
            "收錄 5 km 的紀錄",
            id="distance",
        ),
        pytest.param(
            "publisher",
            "covers surveys by Lumen",
            {"organization": "Lumen"},
            "covers surveys by Lumen",
            id="publisher",
        ),
        pytest.param(
            "format",
            "records pdf files",
            {"formats": ["PDF"]},
            "records pdf files",
            id="listed-format",
        ),
        pytest.param(
            "period",
            "收錄 2022 年的資料",
            {"coverage": {"start": "2022", "end": None}},
            "收錄 2022 年的資料",
            id="period",
        ),
        pytest.param(
            "place",
            "收錄花蓮的資料",
            {"inferred_county": "10015"},
            "收錄花蓮的資料",
            id="inferred-county",
        ),
        pytest.param(
            "excerpt",
            "收錄 34 筆",
            {"resources": [{"excerpt": "34 筆"}]},
            "收錄 34 筆",
            id="excerpt",
        ),
        pytest.param(
            "description",
            "收錄 PDF 檔案",
            {"description": "收錄 PDF 檔案"},
            "收錄 PDF 檔案",
            id="pdf-in-description",
        ),
        pytest.param(
            "title",
            "收錄 2022 年資料",
            {"coverage": {"start": "2022", "end": None, "source": "title"}},
            "收錄 2022 年資料",
            id="year-in-title",
        ),
        pytest.param(
            None,
            "收錄 4 筆",
            {"title": "4", "description": "4 筆"},
            "收錄 4 筆",
            id="two-fields",
        ),
        pytest.param(
            None,
            "收錄 5 km",
            {"title": "5", "description": "距離 8 km"},
            "",
            id="unsupported-unit",
        ),
        pytest.param(
            "description",
            "收錄臺南的雨量",
            {"description": "臺南市"},
            "收錄臺南的雨量",
            id="city",
        ),
        pytest.param(
            "format",
            "收錄 CSV 檔案",
            {"formats": ["CSV"]},
            "收錄 CSV 檔案",
            id="format",
        ),
        pytest.param(
            "filename",
            "收錄 81 筆",
            {"resources": FILES},
            "收錄 81 筆",
            id="filename",
        ),
        pytest.param(
            "column",
            "收錄 Kappa 指數",
            {"resources": FILES},
            "收錄 Kappa 指數",
            id="column",
        ),
        pytest.param(
            "description",
            "收錄 7 筆，另含 88 筆",
            {"description": "7 筆"},
            "收錄 7 筆",
            id="cut-unsupported-count",
        ),
        pytest.param(
            None,
            "收錄 7 筆",
            {"title": "7 筆", "description": "7 筆"},
            "收錄 7 筆",
            id="ambiguous-count",
        ),
        pytest.param(
            None, "收錄 7 筆", {"tags": ["7 筆"]}, "收錄 7 筆", id="tags"
        ),
        pytest.param(
            None,
            "收錄 7 筆，另含 8 筆",
            {"title": "7 筆", "description": "8 筆"},
            "收錄 7 筆，另含 8 筆",
            id="split-counts",
        ),
        pytest.param(
            None,
            "收錄 7 筆，另含嘉義市",
            {"description": "7 筆"},
            "",
            id="unsupported-city",
        ),
        pytest.param(None, "收錄水溫", {}, "收錄水溫", id="ordinary-prose"),
        pytest.param(
            None,
            "covers studies by Orion",
            {},
            "covers studies by Orion",
            id="request-name",
        ),
        pytest.param(
            None,
            "收錄 7 筆",
            {"description": "7 筆", "title": "收錄 7 筆"},
            "收錄 7 筆",
            id="repeated-title",
        ),
    ],
)
def test_source_fields_follow_only_the_kept_checks(
    field: str | None,
    words: str,
    facts: dict,
    expected: str,
):
    if "inferred_county" in facts:
        record = dataset_input(
            1,
            document(IDS[0]),
            {**conditions(None, None), **facts},
        )
    else:
        record = dataset(**facts)
    [item] = shown(
        {**draft(1, words), "field": "publisher"},
        datasets=[record],
        request="Orion",
        english=words.isascii(),
    )
    if field is None:
        assert "field" not in item
    else:
        assert item["field"] == field
    if expected:
        # A repeated title cannot stand in for the explanation.
        closing_quote = "”" if words.isascii() else "〉"
        explanation = item["text"].partition(closing_quote)[2]
        assert expected in explanation
        if expected != words:
            assert words not in explanation
    else:
        assert item["text"] == f"〈{record['title']}〉。"


def test_format_in_a_file_description_needs_the_full_clause():
    doc = document(IDS[0], notes="", resource_context=())
    facts = conditions(None, None)
    facts["resource_descriptions"] = [("", "照片", "只收錄 PDF 檔案")]
    record = dataset_input(1, doc, facts)
    for words, allowed in (
        ("只收錄 PDF 檔案", True),
        ("收錄 PDF 報告", False),
    ):
        [item] = shown(draft(1, words), datasets=[record])
        assert (words in item["text"]) == allowed
        assert "field" not in item


def test_shared_file_evidence_does_not_choose_a_preview():
    files = [
        (key, name, words)
        for key, name, words in (
            (IDS[1], "first", "7 sites"),
            (IDS[2], "second", "7 samples"),
        )
    ]
    record = dataset_input(
        1,
        document(
            IDS[0],
            notes="",
            resource_context=[
                {
                    "resource_id": key,
                    "name": name,
                    "format": "CSV",
                    "columns": [],
                    "excerpt": "",
                }
                for key, name, _ in files
            ],
        ),
        {**conditions(None, None), "resource_descriptions": files},
    )
    [item] = shown(draft(1, "收錄 7 筆"), datasets=[record])
    assert "收錄 7 筆" in item["text"]
    assert "resource_id" not in item


def test_summary_uses_the_same_remarks_as_the_card():
    from depositarai.api.retrieval.card_text import fallback

    doc = document(IDS[0], notes="")
    remarks = "僅限花蓮縣試測。" * 60
    card = fallback(
        doc, {"remarks": remarks}, topic="", wanted_formats=set(), evidence=[]
    )
    record = dataset_input(
        1, doc, {**conditions(None, None), "remarks": remarks}
    )
    assert record["description"] == card["summary"]["text"]
    [item] = shown(draft(1, "收錄花蓮縣試測"), datasets=[record])
    assert "花蓮縣試測" in item["text"]
    assert "field" not in item
    old = dataset_input(1, doc, conditions(None, None))
    assert old["description"] == ""


def test_file_citation_follows_only_the_surviving_evidence():
    files = [
        {
            "resource_id": key,
            "name": name,
            "format": "CSV",
            "columns": columns,
            "excerpt": "",
        }
        for key, name, columns in (
            (IDS[1], "river 81", ["12 km", "Kappa", "shared"]),
            (IDS[2], "pond", ["12 cm", "嘉義市", "shared"]),
        )
    ]
    record = dataset_input(
        1, document(IDS[0], resource_context=files), conditions(None, None)
    )
    model = overview.model_input("water", [record])
    assert all(file["resource_id"] not in model for file in files)
    for words, field, key in (
        ("records depths of 12 cm", "column", IDS[2]),
        ("收錄 12 km 的資料，另有 12 cm 和 99 筆", "column", IDS[1]),
        ("收錄 Kappa 指數", "column", IDS[1]),
        ("records surveys in Chiayi", "column", IDS[2]),
        ("收錄 81 筆", "filename", IDS[1]),
        ("收錄 12 筆", "column", None),
        ("收錄 shared 指數", "column", None),
        ("收錄 12 km 和 12 cm", "column", None),
        ("收錄 12 km（另有 12 cm", None, None),
    ):
        [item] = shown(
            {**draft(1, words), "resource_id": IDS[3]},
            datasets=[record],
            english=words.isascii(),
        )
        assert item.get("field") == field, item
        assert item.get("resource_id") == key, item
        assert ("resource_id" in item) == bool(key)


def test_file_citation_needs_a_visible_preview_and_an_id():
    file = {
        "name": "report",
        "format": "PDF",
        "columns": [],
        "excerpt": "12 km",
    }
    for key in (None, IDS[1]):
        record = dataset_input(
            1,
            document(IDS[0], resource_context=[{**file, "resource_id": key}]),
            {**conditions(None, None), "resource_names": [("嘉義市", "PDF")]},
        )
        [item] = shown(draft(1, "收錄 12 km 的資料"), datasets=[record])
        assert item["field"] == "excerpt"
        assert item.get("resource_id") == key
        assert ("resource_id" in item) == bool(key)
    [item] = shown(draft(1, "收錄嘉義市的資料"), datasets=[record])
    assert "resource_id" not in item
    assert "嘉義市" in item["text"]


def test_source_field_follows_the_rendered_explanation():
    for words, record, expected in (
        (
            "收錄 7 筆，另含 88 筆嘉義市",
            dataset(description="7 筆", organization="嘉義市"),
            "description",
        ),
        (
            "river gauges cover 7 samples",
            dataset(title="River gauges", description="7 samples"),
            None,
        ),
    ):
        [item] = shown(
            draft(1, words), datasets=[record], english=words.isascii()
        )
        assert item.get("field") == expected, item
        if words.isascii():
            assert "cover 7 samples" in item["text"]
        else:
            assert "嘉義市" not in item["text"]


def test_file_year_needs_a_name_on_the_card():
    for name, expected in (("river 2024", "filename"), ("river", None)):
        file = {"name": name, "format": "CSV", "columns": [], "excerpt": ""}
        record = dataset_input(
            1,
            document(IDS[0], resource_context=[file]),
            conditions(None, None, [2024]),
        )
        [item] = shown(draft(1, "收錄 2024 年資料"), datasets=[record])
        assert "收錄" in item["text"]
        assert item.get("field") == expected


class CitationTests(unittest.TestCase):
    def test_a_file_needs_a_preview_field_and_a_valid_id(self):
        for field, key in (
            (None, IDS[1]),
            ("title", IDS[1]),
            ("column", "bad"),
        ):
            with self.assertRaises(ValueError):
                OverviewSentence.model_validate(
                    {
                        "text": "Ponds",
                        "sources": [1],
                        "field": field,
                        "resource_id": key,
                    }
                )

    def test_only_one_source_and_a_field_name_can_be_marked(self):
        for sources, field in (([1, 2], "title"), ([1], "Pond count: 8")):
            with self.assertRaises(ValueError):
                OverviewSentence.model_validate(
                    {"text": "Ponds", "sources": sources, "field": field}
                )

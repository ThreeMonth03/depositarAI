"""Check what survives in the sentence, including its punctuation."""

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from depositarai.api.conversation.overview.sentences import checked_sentences
from tests.api.conversation.test_overview import text


def _kept(source: str, claim: str):
    return "收錄" in text(
        f"收錄測站 {claim} 的資料", description=f"測站 {source} 的資料"
    )


@pytest.mark.parametrize(
    ("first", "second", "supported"),
    [
        ("1，5", "15", False),
        ("1,5", "15", False),
        ("1，5", "1、5", True),
        ("1,5", "1 5", True),
        ("1,500", "1500", True),
        ("1，500", "1500", True),
        ("12,345,678", "12345678", True),
        ("1,500.25", "1500.25", True),
        ("1234,567", "1234567", False),
        ("1,23,456", "123456", False),
        ("1,500,5", "15005", False),
        ("1.2,345", "1.2345", False),
        ("0,123", "0123", False),
        ("1.5", "1,5", False),
        ("1.5", "15", False),
        ("1.2.3", "123", False),
        ("0.05", "0.5", False),
        ("0.50", ".5", True),
        ("5.00", "5", True),
        ("1 5", "15", False),
        ("1/5", "15", False),
        ("1-5", "15", False),
        ("１，５", "15", False),
        ("１２", "12", True),
        ("0", "000", False),
        ("A007", "A7", False),
        ("００１", "001", True),
        ("零零七", "007", True),
        ("零零七", "7", False),
        ("2010–2015", "2010 - 2015", True),
        ("2010–2015", "2011–2015", False),
        ("1-5", "1–5", True),
        ("−5", "-5", True),
        ("-5", "5", False),
        ("負五", "-5", True),
        ("負五", "5", False),
        ("5°C", "5 °C", True),
        ("5°C", "5 km", False),
        ("5 km", "5 m", False),
        ("5公里", "5 公里", True),
        ("5", "5", True),
        ("二十五", "25", True),
        ("二〇一五", "2015", True),
        ("一百零二", "102", True),
        ("兩", "2", True),
        ("一、五", "15", False),
        ("民國112年", "2023年", True),
        ("民國一百一十二年", "2023年", True),
        ("民國112年", "112年", False),
        ("民國112年", "2024年", False),
    ],
)
def test_number_support_in_both_directions(
    first: str, second: str, supported: bool
):
    assert _kept(first, second) == supported
    assert _kept(second, first) == supported


@given(
    left=st.integers(1, 9999),
    right=st.integers(1, 99),
    separator=st.text(
        alphabet=",，、.． /／-–—−　\t\n;；:：·", min_size=1, max_size=4
    ),
)
@example(left=1, right=5, separator="，")
def test_separated_numbers_cannot_support_their_concatenation(
    left: int, right: int, separator: str
):
    # The last group is too short for thousands, even after width folding.
    assert not _kept(f"{left}{separator}{right}", f"{left}{right}")


def test_each_number_must_come_from_the_cited_record():
    record = {
        "number": 1,
        "title": "綠島溪流水質",
        "description": "測站 1，5",
        "coverage": {"start": None, "end": None},
        "file_years": [],
        "formats": [],
    }
    sentences, _ = checked_sentences(
        [{"source": 1, "contains": "收錄測站 15 的資料", "match": "yes"}],
        [record],
        "找測站 15",
        english=False,
    )
    [sentence] = sentences
    assert sentence["text"] == "〈綠島溪流水質〉。"


def test_file_years_are_evidence_but_the_source_rank_is_not():
    assert "收錄" in text("收錄2023年的資料", file_years=[2023])
    assert "收錄" not in text("收錄1號測站的資料", file_years=[2023])


def test_a_bare_number_cannot_supply_a_measurement():
    assert not _kept("5", "5公里")
    assert not _kept("2019", "2019%")


def test_a_column_with_a_unit_is_still_supported():
    assert "收錄" in text("收錄距離（公里）的資料", description="距離（公里）")
    assert "收錄" in text("收錄5的資料", description="距離5公里")


def test_a_measurement_must_use_the_number_it_was_given_with():
    assert "收錄" not in text(
        "收錄5 km的資料", description="溫度5°C，距離8 km"
    )

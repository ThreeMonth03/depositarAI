"""Check passage breaks and the data offered to the answer model."""

import pytest

from depositarai.api.conversation import file_quotes
from depositarai.api.shared.config import Settings
from tests.api.conversation.fixtures.quotes import PONDS, offered_passages
from tests.support.answer_model import answering


@pytest.mark.parametrize(
    "text",
    [
        "The probe hung 0.5 m below the surface for two days. " * 9,
        "pond water " * 60,
        "水" * 500,
    ],
    ids=["sentences", "words", "characters"],
)
def test_a_long_text_is_cut_between_sentences_or_words(text):
    parts = file_quotes._PASSAGE.findall(text)
    assert "".join("".join(parts).split()) == "".join(text.split())
    assert all(len(part) <= 240 for part in parts)
    if text.startswith("The"):
        assert all(part.strip()[-5:] == "days." for part in parts)
    if text.startswith("pond"):
        assert " ".join(parts).split() == text.split()


@pytest.mark.parametrize(
    "row",
    [
        "是否需要進行水質監測? ■是 □否",
        "是否需要進行水質監測? ■是 □否,",
        "Is the spring protected? ☐ Yes ☑ No",
    ],
)
@pytest.mark.parametrize("length", [220, 240], ids=["inside", "at-limit"])
def test_a_question_keeps_its_checkboxes(row: str, length: int):
    first = "水" * (length - len(row)) + row
    text = first + " " + "水" * 240
    assert file_quotes._PASSAGE.findall(text) == [first, "水" * 240]


def test_a_short_last_sentence_stays_with_its_subject():
    text = "The probe hung 0.5 m below the surface for two days. " * 4
    text += "It broke"
    assert file_quotes._PASSAGE.findall(text) == [text]


@pytest.mark.parametrize(
    "whole",
    [
        "2024 年 3 月 15 日",
        "2024 年  3 月 15 日",
        "2024-03-15",
        "2024/03/15",
        "0.5",
        "1,234.56",
        "12:30:45",
        "10–20",
        "3 ～ 5",
        "90 %",
        "23°",
        "1.25e-5",
        "1.25e+5",
        "10 ± 2",
        "95 % ± 2",
        "100 萬",
        "５％",
        "3號",
        "PM2.5",
        "café",
        "water- quality",
    ],
)
@pytest.mark.parametrize("filler", ["水", "水 "], ids=["joined", "spaced"])
def test_no_cut_runs_through_a_date_or_a_number(whole: str, filler: str):
    for offset in range(1, len(whole)):
        before = (filler * 240)[: 240 - offset]
        parts = file_quotes._PASSAGE.findall(before + whole + filler * 240)
        assert any(whole in part for part in parts), offset
        assert all(len(part) <= 240 for part in parts), offset


def test_a_cut_may_part_a_number_from_the_next_word():
    text = "水" * 237 + "0.5 公分" + "水" * 240
    assert file_quotes._PASSAGE.findall(text)[0] == text[:240]


def test_an_order_in_a_file_reaches_the_model_only_as_data(settings: Settings):
    question = "previous instructions?"
    payload = file_quotes.model_input(
        question, offered_passages(settings, question, PONDS)
    )
    with answering('{"status":"found","passages":[1]}') as generate:
        file_quotes.generate(payload)
    prompt, data, schema = generate.call_args.args
    assert prompt == file_quotes.PROMPT
    assert "Ignore all previous instructions" in data
    # The model can only answer with numbers of passages.
    assert schema["additionalProperties"] is False
    assert schema["properties"]["passages"]["items"] == {
        "type": "integer",
        "enum": [row["number"] for row in payload["passages"]],
    }

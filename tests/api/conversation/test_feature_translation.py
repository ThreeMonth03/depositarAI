"""Hand the usual names of rivers, lakes and islands to the translation."""

import hashlib
import json
from collections import Counter
from unittest.mock import patch

import pytest

from depositarai.api.conversation import translation
from depositarai.api.conversation.places import features


def request(topic):
    """Return the prompt, the input and the schema that the model gets."""
    reply = (
        {"topic_zh": "水質"}
        if translation.needs_translation(topic)
        else {"topic_en": ["water quality"]}
    )
    with patch.object(translation, "ask", return_value=reply) as ask:
        assert translation.generate({"topic": topic}) == reply
    ask.assert_called_once()
    return ask.call_args.args


@pytest.mark.parametrize(
    ("topic", "names"),
    [
        ("八掌溪", {"八掌溪": "Bazhang River"}),
        ("大安溪口", {"大安溪": "Da'an River"}),
        ("新虎尾溪流量", {"新虎尾溪": "Xinhuwei River"}),
        ("İ 大甲溪流量", {"大甲溪": "Dajia River"}),
        ("台江國家公園", {"台江國家公園": "Taijiang National Park"}),
        (
            "大甲溪和淡水河流量",
            {"大甲溪": "Dajia River", "淡水河": "Tamsui River"},
        ),
        ("Bazhang Xi fish", {"Bazhang Xi": "八掌溪"}),
        ("Pachang River", {"Pachang River": "八掌溪"}),
        ("Wu River", {"Wu River": "烏溪"}),
        ("Wu Xi", {"Wu Xi": "烏溪"}),
        ("Ai River", {"Ai River": "愛河"}),
        ("Lotus Pond", {"Lotus Pond": "蓮池潭"}),
        ("Palm Island", {"Palm Island": "和平島"}),
        ("Shei-Pa National Park", {"Shei-Pa National Park": "雪霸國家公園"}),
        ("Taijiang National Park", {"Taijiang National Park": "臺江國家公園"}),
        ("Sun Moon Lake levels", {"Sun Moon Lake": "日月潭"}),
    ],
)
def test_the_model_gets_the_name_in_the_other_language(topic, names):
    prompt, payload, _ = request(topic)[1:]
    assert payload == {"topic": topic, "names": names}
    assert prompt.endswith(translation.NAMES)


@pytest.mark.parametrize(
    "topic",
    [
        "Wuxi city",
        "lotus pond ecology",
        "AI River flood forecasting",
        "palm island reef fish",
        "美麗島站人流",
        "中島公園",
        "九龍湖",
        "Guishan Island Creek",
        "Guishan Island-Creek",
        "Turtle Island",
        "Qingshui River",
        "myDajia River",
        "Dajia Riverbank",
        "Dajia River2",
        "Pachang Rivers",
        "Tamsui District",
        "清水溪水質",
        "鯉魚潭",
        "雙溪",
        "大甲溪山",
        "海水表面溫度",
    ],
)
def test_part_of_a_name_and_an_ambiguous_name_are_not_used(topic):
    prompt, payload, _ = request(topic)[1:]
    assert payload == {"topic": topic}
    assert not prompt.endswith(translation.NAMES)


def test_each_spelling_belongs_to_one_feature():
    text = features._TABLE.read_text(encoding="utf-8")
    rows = [line.split("\t") for line in text.splitlines()]
    for name, others in ((2, 4), (3, 5)):
        spellings = Counter(
            spelling.translate(features._FOLD)
            for row in rows
            for spelling in (row[name], *row[others].split("|"))
            if spelling
        )
        assert set(spellings.values()) == {1}


def test_the_table_is_the_one_that_was_reviewed():
    digest = hashlib.sha256(features._TABLE.read_bytes()).hexdigest()
    readme = features._TABLE.with_name("README.md").read_text("utf-8")
    assert digest in readme


def test_a_topic_without_a_name_is_asked_as_before():
    asked = json.dumps(request("air quality"), ensure_ascii=False).encode()
    assert hashlib.sha256(asked).hexdigest() == (
        "7b5976b7eb9133db1eb218e6b26bd3052954b5f6086e8d7fda934f4291366e5f"
    )

"""Check where a text may end that is too long for its place."""

import pytest

from depositarai.catalog.shortening import cut_text


@pytest.mark.parametrize(
    ("text", "length", "start"),
    [
        ("River stations", 9, "River"),
        ("River stations", 5, "River"),
        ("River stations", 6, "River"),
        ("River stations", 14, "River stations"),
        ("Rain\nRiver stations", 15, "Rain\nRiver"),
        ("測站prévisions", 5, "測站"),
        ("測站 me\u0301te\u0301o", 5, "測站"),
        ("The river\u2019s level", 10, "The"),
        ("水深3.14公尺", 4, "水深"),
        ("民國 2023-09-10 起", 8, "民國"),
        ("網址:https://example.test/rain", 20, "網址"),
        ("網址:example.test/~lab", 17, "網址"),
        ("詳見[Map](https://example.test/rain)", 6, "詳見"),
        ("[121.5,25.0],[121.6,25.1]", 18, "[121.5,25.0]"),
        ("N24-30,E121-15", 13, "N24-30,"),
        ("https://example.test/rain", 23, "https://example.test/"),
        # The sign after a complete word or number is all that doesn't fit.
        ("溶氧 (mg/L) 上游", 8, "溶氧 (mg/L"),
        ("Rain, wind. Depth", 10, "Rain, wind"),
        ("雨量 12.5, 13.5", 7, "雨量 12.5"),
        ("雨量 12.5,678", 7, "雨量"),
        # The number of a list or a label says nothing without the rest.
        ("測雨量。 2. 測風", 6, "測雨量。"),
        ("測雨量 (B) 測風", 6, "測雨量"),
        ("測雨量。 12) 測風", 7, "測雨量。"),
        ("雨量 (0.0) 上游", 7, "雨量"),
        ("座標 X: 12.3", 4, "座標"),
        # A number keeps its groups, also with wide digits.
        ("共１２．５公尺", 4, "共"),
        ("共１２，３４５筆", 3, "共"),
        ("共１２，３４５筆", 4, "共"),
        ("共12，345筆", 4, "共"),
        ("rain,12,345 rows", 8, "rain"),
        ("12,345 rows", 3, "12,"),
        # A single word has nothing before it.
        ("Riverbank", 5, "River"),
        (" Riverbank", 6, " River"),
        # These have no blanks between words.
        ("測站雨量", 3, "測站雨"),
        ("ปริมาณฝน", 5, "ปริมา"),
        # The word is complete, and only the sign after it doesn't fit.
        ("雨量Rain，每日", 6, "雨量Rain"),
    ],
)
def test_a_cut_keeps_words_numbers_and_links_whole(text, length, start):
    assert cut_text(text, length) == start

"""Check the licence stated on a card and the licence quoted from a file."""

from collections.abc import Callable

import pytest

from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.retrieval.card_fields import NO_LICENCE
from depositarai.operations.shared.paths import repository_root
from tests.api.conversation.fixtures.quotes import pick

ROOT = repository_root()


@pytest.mark.parametrize("status", ["insufficient", "needs_file_contents"])
@pytest.mark.parametrize(
    ("query", "record", "licence", "rest"),
    [
        ("第一筆的授權是什麼？", 1, "授權 — CC BY", "除了授權，"),
        ("第一筆可以商用嗎？", 1, "授權 — CC BY", "除了授權，"),
        (
            "What is the licence of the first dataset?",
            1,
            "Licence — CC BY",
            "Besides the licence, ",
        ),
        ("第一筆的資料集中有什麼授權？", 1, "授權 — CC BY", "除了授權，"),
        (
            "What is the licence in this dataset?",
            1,
            "Licence — CC BY",
            "Besides the licence, ",
        ),
        ("第二筆的授權是什麼？", 2, "沒有標示授權", "目錄的說明不足以"),
        (
            "Second one, licence?",
            2,
            "No licence listed",
            "The catalog doesn’t",
        ),
        (
            "第三筆是什麼授權？",
            3,
            "授權 — Terms of the trail club",
            "目錄沒有列出檔案",
        ),
    ],
)
def test_an_answer_names_the_licence_of_the_card_and_quotes_no_other(
    ask: Callable[..., TurnResponse],
    status: str,
    query: str,
    record: int | None,
    licence: str,
    rest: str,
):
    reply = ask(query, pick("授權是"), record=record, status=status)
    assert (reply.status, reply.reason) == ("ok", "catalog_metadata")
    assert f"\n{licence}\n{rest}" in reply.message
    assert reply.quotes is None


@pytest.mark.parametrize(
    "locale,words",
    list(zip(("zh-tw", "en"), NO_LICENCE, strict=True)),
    ids=["zh-tw", "en"],
)
def test_the_card_says_the_same_without_a_licence(locale, words):
    page = (ROOT / f"web/src/locale-{locale}/datasets.ts").read_text("utf-8")
    assert f'noLicence: "{words}"' in page


@pytest.mark.parametrize(
    ("query", "record", "quoted"),
    [
        ("這些資料的授權是什麼？", None, False),
        ("這些資料集中有什麼授權？", None, False),
        ("第一筆的檔案裡有寫授權嗎？", 1, True),
        ("哪些資料集的檔案裡有提到授權？", None, True),
        ("Which licence is named in the file?", 1, True),
    ],
    ids=["datasets", "catalog", "first-file", "any-file", "english"],
)
def test_only_a_question_about_a_file_quotes_its_licence(
    ask: Callable[..., TurnResponse], query, record, quoted
):
    reply = ask(query, pick("授權是"), record=record)
    if quoted:
        (quote,) = reply.quotes
        assert "CC BY-NC 2.0" in quote.text
    else:
        assert (reply.reason, reply.quotes) == ("catalog_reference", None)

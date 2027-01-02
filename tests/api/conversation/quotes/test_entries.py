"""Ask about a dataset itself: who published it, when it was updated.

The model names the entries. A program prints them, and they never stop the
site from looking into the files for the rest of a question.
"""

import json
import re
from typing import get_args

import pytest

from depositarai.api.conversation import (
    catalog_answers,
    catalog_records,
    file_quotes,
)
from depositarai.api.conversation.entry_lines import EntryName
from depositarai.api.conversation.wire.older_websites import (
    TURN_CONTRACT_HEADER,
    downgrade_turn,
)
from depositarai.api.conversation.wire.public_replies import (
    MESSAGES,
    UNAVAILABLE,
)
from depositarai.api.retrieval.results import card_fields
from depositarai.transport.version import ABOUT_SITE_VERSION
from tests.api.conversation.fixtures.quotes import (
    NOTHING,
    entry,
    operations,
    pick,
)
from tests.support.described_datasets import (
    COMPLETE,
    GAPS,
    LONG,
    RECORDS,
    DescribedDatasets,
)

TITLE = "《範例灣水質監測》"
MODEL = "conversation_catalog_answer"
LOOK = "needs_file_contents"
REPORT = (
    "水溫以手持式溫度計在水面下二十公分量測。" * 3
    + "本報告的授權是 CC BY-NC 2.0。"
)
_TEXTS = [
    entry("example-bay-water", 1, "調查報告.pdf", "PDF", REPORT),
    entry("example-bay-water", 2, "測站.csv", "CSV", ["測站", "水深"]),
]


def files(texts):
    return [
        {
            "id": text["context"]["resource_id"],
            "name": text["context"]["name"],
            "format": text["context"]["format"],
            "url": f"https://files.example.org/{number}",
        }
        for number, text in enumerate(texts)
    ]


BAY = dict(
    RECORDS[0],
    author="陳範例 chen@example.org, 林範例",
    license_title="Creative Commons Attribution",
    resources=files(_TEXTS),
)
EMPTY = dict(
    RECORDS[0],
    id=LONG,
    name="example-empty",
    notes="",
    organization=None,
    process_step="",
    metadata_modified="",
    resources=[],
)


@pytest.fixture
def about(ask):
    """Ask about one of the datasets, with the reply of the model."""
    catalogs = []

    def turn(
        query,
        *dataset,
        records=(BAY, RECORDS[1], EMPTY),
        choice=NOTHING,
        **reply,
    ):
        known = records[0]["id"] == COMPLETE
        texts = {COMPLETE: _TEXTS} if known else {}
        catalogs.append(DescribedDatasets(records, files=texts))
        ask.settings = catalogs[-1].settings
        ask.backend.catalog_answer["dataset"] = [*dataset]
        reply = {"status": "answer", "datasets": [COMPLETE], **reply}
        return ask(query, choice, **reply)

    turn.backend = ask.backend
    yield turn
    for catalog in catalogs:
        catalog.close()


LINES = {
    "publisher": (
        "發布單位 — 範例海洋研究室",
        "Organization — 範例海洋研究室",
    ),
    "author": ("作者 — 陳範例, 林範例", "Author — 陳範例, 林範例"),
    "licence": ("授權 — CC BY", "Licence — CC BY"),
    "time": (
        "資料期間 — 2021-01-04 到 2023-12-25",
        "Period — 2021-01-04 to 2023-12-25",
    ),
    "place": ("地區 — 嘉義縣、嘉義市", "Place — Chiayi County, Chiayi City"),
    "data_type": ("資料類型 — 結構化資料", "Data type — Structured data"),
    "language": ("語言 — 英文、中文", "Language — English, Chinese"),
    "process": (
        "製作過程 — 多參數水質儀在退潮後一小時內測量,每月校正一次。",
        "Method — 多參數水質儀在退潮後一小時內測量,每月校正一次。",
    ),
    "last_updated": ("最後更新 — 2026-03-04", "Last updated — 2026-03-04"),
    "file_count": ("檔案數 — 2", "Files — 2"),
}


@pytest.mark.parametrize("name", get_args(EntryName))
def test_an_entry_with_a_value_answers_alone(about, monkeypatch, name):
    monkeypatch.setattr(file_quotes, "file_texts", None)
    for query, line in zip(
        ("這筆呢？", "What about this one?"), LINES[name], strict=True
    ):
        # The model can name an entry twice.
        reply = about(query, name, name)
        assert (reply.status, reply.reason) == ("ok", "catalog_metadata")
        assert reply.message == f"{TITLE}\n{line}"
        assert reply.catalog_sources == [] and reply.quotes is None
        assert reply.catalog_record_id == COMPLETE


@pytest.mark.parametrize(
    ("name", "zh", "en"),
    [
        ("publisher", "發布單位 — 未填寫", "Organization — Not given"),
        ("author", "作者 — 未填寫", "Author — Not given"),
        ("licence", "沒有標示授權", "No licence listed"),
        ("place", "地區 — 內容無法讀取", "Place — Can't be read"),
        ("process", "製作過程 — 未填寫", "Method — Not given"),
        ("last_updated", "最後更新 — 未填寫", "Last updated — Not given"),
    ],
)
def test_without_a_value_the_site_looks_into_the_files(about, name, zh, en):
    record = dict(
        BAY,
        organization=None,
        author="0912-345-678",
        license_id="notspecified",
        license_title="",
        spatial="{",
        process_step="",
        metadata_modified="",
    )
    for query, line, nothing in (
        ("這筆呢？", zh, "檔案中已讀取的部分也沒有答案。"),
        (
            "What about this one?",
            en,
            "The parts of its files that this site has read",
        ),
    ):
        reply = about(query, name, records=[record])
        assert reply.message.startswith(f"{TITLE}\n{line}\n")
        assert nothing in reply.message
        assert operations(about.backend)[-1] == file_quotes.OPERATION
        found = about(query, name, records=[record], choice=pick("溫度計"))
        assert found.message.startswith(f"{TITLE}\n{line}\n")
        assert "手持式溫度計" in found.quotes[0].text


def test_a_value_that_the_site_found_itself_says_so(about):
    reply = about(
        "What period and language?", "time", "language", datasets=[GAPS]
    )
    assert reply.message.splitlines()[1:] == [
        "Period — 2023 (read from the title, "
        "possibly the period of the project)",
        "Language — Chinese (read from the text of the record)",
    ]
    reply = about("這筆的期間和語言？", "time", "language", datasets=[GAPS])
    assert reply.message.splitlines()[1:] == [
        "資料期間 — 2023（由標題判讀，可能為計畫年份）",
        "語言 — 中文（由資料集文字判讀）",
    ]


@pytest.mark.parametrize("status", [LOOK, "insufficient"])
@pytest.mark.parametrize(
    ("query", "name", "words"),
    [
        ("第一筆的水溫是怎麼量的？", "process", "手持式溫度計"),
        ("第一筆的檔案裡有寫授權嗎？", "licence", "CC BY-NC 2.0"),
    ],
)
def test_quotes_stand_below_the_chosen_entry(
    about, status, query, name, words
):
    reply = about(query, name, choice=pick(words), status=status)
    assert (reply.status, reply.reason) == ("ok", "catalog_metadata")
    assert reply.message.startswith(
        f"{TITLE}\n{LINES[name][0]}\n檔案中有這些相關段落。"
    )
    assert words in reply.quotes[0].text
    assert reply.catalog_sources == []


def test_a_file_without_an_answer_is_no_refusal_of_the_entry(about):
    reply = about("How was it measured?", "process", status=LOOK)
    assert (reply.status, reply.reason) == ("ok", "catalog_metadata")
    lines = reply.message.splitlines()
    assert lines[:2] == [TITLE, LINES["process"][1]]
    assert lines[2].startswith("The parts of the files that were read")
    assert {link.name for link in reply.catalog_sources} == {
        "調查報告.pdf",
        "測站.csv",
    }


@pytest.mark.parametrize(
    ("query", "lang"),
    [
        ("第一筆是誰發布的？平均水溫是多少？", 0),
        ("Who published it, and what was the average temperature?", 1),
    ],
)
def test_values_in_a_file_stay_unread_below_the_entry(about, query, lang):
    reply = about(query, "publisher", status=LOOK)
    assert (reply.status, reply.reason) == ("ok", "catalog_metadata")
    assert reply.message == "\n".join(
        [TITLE, LINES["publisher"][lang], catalog_answers.UNREAD_FILES[lang]]
    )
    alone = about(query, status=LOOK)
    assert alone.message == MESSAGES["file_contents_unavailable"]


def test_the_site_asks_for_the_file_below_the_entry(about):
    query = "Who published it, and which file has images?"
    shown = {"status": "ambiguous_file", "datasets": [COMPLETE, GAPS]}
    reply = about(query, "publisher", **shown)
    assert reply.status == "clarification_required"
    # The entry shows which dataset it is, so only the file is open.
    assert reply.catalog_record_id == COMPLETE
    assert reply.message.startswith(f"{TITLE}\n{LINES['publisher'][1]}\n")
    assert "Which file do you mean?" in reply.message
    assert "Which dataset" in about(query, **shown).message


def test_entries_stand_above_the_cited_file(about):
    query = "Who published it, and how big is the PDF?"
    alone = about(query, cited=["size"])
    reply = about(query, "publisher", cited=["size"])
    title, *rest = alone.message.splitlines()
    assert reply.message.splitlines() == [title, LINES["publisher"][1], *rest]
    assert reply.catalog_sources == alone.catalog_sources != []
    assert file_quotes.OPERATION not in operations(about.backend)

    # A description can leave something open, so the files follow.
    reply = about(
        query, "publisher", cited=["description"], choice=pick("溫度計")
    )
    assert LINES["publisher"][1] in reply.message
    assert reply.catalog_sources == alone.catalog_sources
    assert reply.quotes


def test_a_missing_entry_keeps_the_cards_words_and_whole_numbers(about):
    opening = "雨" * 314
    record = dict(BAY, author="", notes=opening + " 123456789 birds")
    reply = about("Who wrote it?", "author", records=[record])
    assert f"Dataset description — {opening}..." in reply.message
    assert "12345" not in reply.message
    record["notes"] = "[Counts](./table) for each station."
    reply = about("Who wrote it?", "author", records=[record])
    assert "Dataset description — Counts for each station." in reply.message
    record["notes"] = f"**{record['title']}**"
    reply = about("Who wrote it?", "author", records=[record])
    assert "Dataset description" not in reply.message


@pytest.mark.parametrize(
    ("notes", "shown"),
    [("雨" * 320, "雨" * 320), ("雨" * 321, "雨" * 317 + "...")],
)
def test_a_long_description_ends_in_dots(about, notes, shown):
    record = dict(BAY, author="", notes=notes)
    reply = about("Who wrote it?", "author", records=[record])
    assert f"Dataset description — {shown}" in reply.message.splitlines()


def test_the_method_stands_once(about):
    record = dict(BAY, notes="")
    reply = about(
        "怎麼量的？", "process", records=[record], cited=["description"]
    )
    assert reply.message.count("多參數水質儀") == 1
    reply = about("怎麼量的？", records=[record], cited=["description"])
    assert "摘自處理步驟 — 多參數水質儀" in reply.message


@pytest.mark.parametrize("chosen", [(), ("licence",)])
def test_a_licence_has_one_text(about, chosen):
    line = LINES["licence"][1]
    # The program knows the first question, the second one only the model.
    asked = about("What is the licence?", *chosen)
    assert asked.message.count(line) == 1
    assert line in about("Who owns the copyright?", "licence").message
    both = about("What licence, and who published it?", "publisher", *chosen)
    assert {*both.message.splitlines()} == {
        TITLE,
        LINES["publisher"][1],
        line,
    }
    # No remark on an answer that has more than the licence.
    rest = about(
        "What licence, who published it and what was the average depth?",
        "publisher",
        status=LOOK,
    )
    assert rest.message.splitlines() == [
        TITLE,
        LINES["publisher"][1],
        line,
        catalog_answers.UNREAD_FILES[1],
    ]
    cited = about("What licence and file size?", *chosen, cited=["size"])
    assert "Besides the licence" not in cited.message
    # A report can have a licence of its own, so only another entry opens it.
    query, status = "The licence, and how was it measured?", LOOK
    choice = pick("溫度計")
    assert not about(query, *chosen, choice=choice, status=status).quotes
    reply = about(query, "process", *chosen, choice=choice, status=status)
    assert line in reply.message and reply.quotes


def test_an_open_licence_without_a_name_does_not_end_the_answer(about):
    record = dict(BAY, license_id="", license_title="", isopen=True)
    direct = about("What is the licence?", records=[record]).message
    line = "Licence — Open (commercial use allowed)"
    assert line in direct.splitlines()
    query = "What are the terms of use?"
    reply = about(query, "licence", records=[record], choice=pick("CC BY-NC"))
    assert line in reply.message.splitlines()
    assert "CC BY-NC 2.0" in reply.quotes[0].text


def test_authors_are_complete_and_without_contacts(about):
    names = ", ".join(f"Author Number{number}" for number in range(25))
    record = dict(BAY, author=f"{names} fish@example.org", organization=None)
    reply = about("Who are the authors?", "author", records=[record])
    assert reply.message == f"{TITLE}\nAuthor — {names}"
    # The check page takes an author instead of the organization.
    reply = about("Who published it?", "publisher", records=[record])
    assert "Organization — Not given" in reply.message
    assert "Author" not in reply.message


@pytest.mark.parametrize(
    ("raw", "shown"),
    [
        ("Sampled  by\nhand.", "Sampled by hand."),
        (
            "[Protocol](https://a.example/x) for sampling",
            "Protocol for sampling",
        ),
        ("逐月彙整。 雨量：https://a.example/x", "逐月彙整。"),
        ("手持溫度計。洽 fish@example.org", "手持溫度計。洽"),
        ("手持溫度計。洽 0912-345-678", "手持溫度計。洽"),
        ("現場以 0912-345-678 聯絡後取樣。", "現場以 聯絡後取樣。"),
        ("逐點量測。見 https://a.example/@23.5,120.1", "逐點量測。見"),
        ("fish@example.org", None),
        ("0912-345-678", None),
        ("未提供", None),
        ("Water was sampled by hand. " * 20, None),
    ],
)
def test_the_method_is_that_of_the_card_without_contacts(about, raw, shown):
    record = dict(BAY, process_step=raw)
    catalog = DescribedDatasets([record], files={})
    card = card_fields(
        catalog.bundle.by_id[COMPLETE],
        catalog.bundle.condition_metadata[COMPLETE],
        catalog.bundle.display[COMPLETE],
        wanted_formats=None,
        interval=None,
    )["presentation"].get("process_step")
    catalog.close()
    if len(raw) > 320:
        shown = card
        assert 300 < len(card) <= 320
    assert card == shown
    line = f"Method — {shown or 'Not given'}"
    query = "How was it measured?"
    for status in ("answer", LOOK):
        reply = about(query, "process", records=[record], status=status)
        assert reply.message.splitlines()[1] == line
        assert not re.search("fish|0912", reply.message)
        # Without the method of the catalog, a file can still have it.
        looked = file_quotes.OPERATION in operations(about.backend)
        assert looked == (status == LOOK or not shown)


@pytest.mark.parametrize("read", [True, False])
def test_entries_without_a_value_are_no_answer(about, read):
    record = dict(BAY, author="", organization=None)
    # Values stand only in the rows, which nobody reads.
    query = "Who made it" + ("?" if read else ", and what was the mean depth?")
    reply = about(query, "author", "publisher", records=[record], status=LOOK)
    assert reply.status == "rejected"
    assert reply.reason == "file_contents_unavailable"
    assert reply.message.splitlines()[:3] == [
        TITLE,
        "Author — Not given",
        "Organization — Not given",
    ]
    assert reply.catalog_record_id == COMPLETE
    assert ("The parts of the files" in reply.message) == read
    assert (catalog_answers.UNREAD_FILES[1] in reply.message) != read
    # A text without a title names no dataset.
    bare = about("What was the mean depth?", records=[record], status=LOOK)
    assert bare.message == MESSAGES["file_contents_unavailable"]
    assert bare.catalog_record_id is None
    # One value is an answer, also beside an entry without one.
    reply = about(query, "author", "time", records=[record], status=LOOK)
    assert (reply.status, reply.reason) == ("ok", "catalog_metadata")


def test_files_that_are_not_public_have_no_number(about):
    file = {
        "id": "00000000-0000-4000-9000-000001000009",
        "name": "魚類紀錄",
        "format": "",
        "url": "",
        "description": "未公開,意者請洽發布者",
    }
    record = dict(RECORDS[1], resources=[file])
    options = {"records": [record], "datasets": [GAPS]}
    note = "檔案未公開，請洽發布者。"
    assert note in about("這筆有幾個檔案？", **options).message
    assert MODEL not in operations(about.backend)
    reply = about("這筆的檔案和期間？", "file_count", "time", **options)
    assert reply.message.splitlines()[1] == f"檔案數 — {note}"


def test_the_model_gets_a_short_value_of_each_entry(about):
    record = dict(BAY, author="", process_step="每月校正一次。" * 20)
    for query, place, missing in (
        ("這筆是誰發布的？", "嘉義縣、嘉義市", "未填寫"),
        ("Who published it?", "Chiayi County, Chiayi City", "Not given"),
    ):
        about(query, "publisher", records=[record])
        payload = next(
            call[1] for call in about.backend.calls if call[0] == MODEL
        )
        values = payload["dataset"]
        assert [row["number"] for row in payload["resources"]] == [1, 2]
        assert list(values) == list(get_args(EntryName))
        assert values["publisher"] == "範例海洋研究室"
        assert values["place"] == place
        assert values["author"] == missing
        assert len(values["process"]) == 80
        assert values["process"].endswith("...")


def test_the_reply_begins_with_the_entries_and_ends_with_the_status():
    schema = catalog_answers.reply_schema({"resources": []})
    order = ["dataset", "citations", "order", "status"]
    assert list(schema["properties"]) == order
    # Without a limit, an unsure model named all ten.
    assert schema["properties"]["dataset"]["maxItems"] == 3
    prompt = catalog_answers.PROMPT
    examples = re.findall(r'\{"dataset".*?"status":"\w+"\}', prompt)
    assert len(examples) == prompt.count("Example:") == 4
    for example in examples:
        assert list(json.loads(example)) == order
        catalog_answers.Selection.model_validate_json(example)


def test_a_dataset_without_files(about):
    options = {"datasets": [COMPLETE, LONG], "record": 2}
    reply = about("Which period does it have?", "time", **options)
    assert reply.catalog_record_id == LONG
    assert reply.message == f"{TITLE}\n{LINES['time'][1]}"
    payload = about.backend.calls[-1][1]
    assert payload["resources"] == []
    schema = catalog_answers.reply_schema(payload)
    assert schema["properties"]["citations"]["maxItems"] == 0
    reply = about("Which period and author?", "time", "publisher", **options)
    lines = reply.message.splitlines()
    assert lines[1:3] == [LINES["time"][1], "Organization — Not given"]
    assert lines[-1] == "The catalog lists no files."
    both = about(
        "Which licence, and who published it?", "publisher", **options
    )
    assert both.message.count("Licence — CC BY 4.0") == 1
    data = reply.model_dump(mode="json")
    downgrade_turn(data, {TURN_CONTRACT_HEADER: str(ABOUT_SITE_VERSION)})
    assert data["message"] == reply.message


@pytest.mark.parametrize("fail", [None, MODEL])
def test_without_files_the_program_can_answer_alone(about, fail, caplog):
    about.backend.fail = fail
    options = {"datasets": [LONG]}
    # The question can have a second part, so the model gets it too.
    reply = about("What is its licence and period?", "time", **options)
    assert "Licence — CC BY 4.0" in reply.message.splitlines()
    assert (LINES["time"][1] in reply.message) == (not fail)
    assert (reply.status, reply.reason) == ("ok", "catalog_metadata")
    reply = about("Who published it?", **options)
    assert MODEL in operations(about.backend)
    assert (f"{MODEL}_failed" in caplog.text) == bool(fail)
    assert reply.message.splitlines() == [
        TITLE,
        "The catalog lists no files.",
    ]
    # With files, the visitor should ask again.
    reply = about("Who published it?", "publisher")
    assert (reply.message == UNAVAILABLE) == bool(fail)


def test_a_dataset_that_is_withdrawn_meanwhile_shows_no_entry(
    about, monkeypatch
):
    monkeypatch.setattr(catalog_records, "still_eligible", lambda *_: False)
    reply = about("Who published it?", "publisher")
    assert reply.reason == "catalog_reference"
    assert reply.catalog_record_id is None
    assert "範例海洋研究室" not in reply.message


def test_an_unknown_entry_refuses_the_whole_choice(about):
    reply = about("Who published it?", "publisher", "invented", cited=["size"])
    assert "invented" not in reply.message
    assert "範例海洋研究室" not in reply.message
    assert "doesn’t say enough" in reply.message

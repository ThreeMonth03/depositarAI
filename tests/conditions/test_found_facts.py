"""Accept only what stands word for word in one text of the record."""

import json
import unicodedata
from contextlib import closing

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from depositarai.conditions import fact_question, found_facts
from depositarai.conditions.completeness import completeness
from depositarai.conditions.found_facts import Found, Question, find
from tests.metadata_sync.sync_fixture import dataset
from tests.support.enrichment import RESOURCE_UUID, resource_enrichment
from tests.support.sealed_catalog_fixture import SealedCatalogFixture

RECORD = {
    "title": "Lake Reed nests",
    "notes": "We counted nests from April to June 2019, always at dawn. "
    "The boat left from the east bank of Lake Reed.",
    "remarks": "調查人員於民國108年4月到6月,在蘆葦湖東岸清點鳥巢。",
    "process_step": "A team of two walked along the shore",
    "keywords": ["water birds", "CC BY 4.0"],
    "files": [
        {
            "name": "nests-2019.csv",
            "description": "Counts of the West Marsh team",
            "format": "CSV",
            "read_text": "",
        },
        {
            "name": "form.pdf",
            "description": "",
            "format": "PDF form",
            "read_text": "Inspection on 3 May 2019. Call 02-2345-6789 "
            "or write to nests@example.org for details.",
        },
    ],
}
APRIL = "We counted nests from April to June 2019"


@pytest.mark.parametrize(
    ("quote", "found"),
    [
        (APRIL, Found(APRIL, "notes")),
        ("water birds", Found("water birds", "keywords")),
        ("A team of two", Found("A team of two", "process")),
        # The title has it, too, and a reader sees the title first.
        ("Lake Reed", Found("Lake Reed", "title")),
        ("nests-2019.csv", Found("nests-2019.csv", "file_name")),
        (
            "Counts of the West Marsh team",
            Found(
                "Counts of the West Marsh team",
                "file_description",
                "nests-2019.csv",
            ),
        ),
        (
            "Inspection on 3 May 2019",
            Found("Inspection on 3 May 2019", "file_text", "form.pdf"),
        ),
        # The page shows the record, so these differences don't get there.
        ("WE COUNTED  nests\nfrom April to June 2019", Found(APRIL, "notes")),
        (
            "民國 108 年 4 月到 6 月，在蘆葦湖東岸",
            Found("民國108年4月到6月,在蘆葦湖東岸", "remarks"),
        ),
    ],
)
def test_a_quote_becomes_the_passage_of_the_record(quote, found):
    assert find(quote, RECORD) == found


@pytest.mark.parametrize(
    "quote",
    [
        pytest.param("We counted nests in May 2018", id="invented"),
        pytest.param(
            "We counted nests from April to June 2020", id="other number"
        ),
        pytest.param(
            "We counted nests from April, always at dawn", id="shortened"
        ),
        pytest.param("We counted nests … 2019", id="shortened with a mark"),
        pytest.param(
            "We counted nests from the east bank of Lake Reed",
            id="joined from one text",
        ),
        pytest.param("Lake Reed nests We counted", id="joined from two"),
        pytest.param("water birds CC BY 4.0", id="joined keywords"),
        pytest.param(
            "Counts of the West Marsh team Inspection on 3 May 2019",
            id="joined files",
        ),
        pytest.param("我們從2019年4月到6月清點鳥巢", id="translated"),
        pytest.param("民国108年4月到6月", id="other script"),
        pytest.param(f"<b>{APRIL}</b>", id="HTML"),
        pytest.param("Inspection on 3 May 201", id="half a number"),
        pytest.param("ounted nests from April", id="half a word"),
        pytest.param("Call 02-2345-6789", id="telephone"),
        pytest.param("write to nests@example.org", id="address"),
        pytest.param("PDF form", id="only a format"),
        pytest.param("東", id="one character"),
        pytest.param(" " * 200 + "Lake Reed", id="far too many spaces"),
        pytest.param("", id="empty"),
        pytest.param(" ,.", id="no letters"),
    ],
)
def test_no_other_quote_is_accepted(quote):
    assert find(quote, RECORD) is None


@pytest.mark.parametrize(
    ("text", "quote"),
    [
        ("We cannot share these data", "We can not share these data"),
        ("We cannot share these data", "not share these data"),
        ("We can't share these data", "We can"),
        ("For non-commercial use", "commercial use"),
        ("Data from 2023.5", "Data from 2023"),
        ("Data from 2019-2023", "Data from 2019"),
        ("1,250 nests", "250 nests"),
        ("At -5 degrees", "5 degrees"),
        ("½ of the nests", "2 of the nests"),
        ("民國一百零八年的調查", "民國一百"),
    ],
)
def test_half_of_a_word_or_a_number_is_no_quote(text, quote):
    text = unicodedata.normalize("NFKC", text)
    assert find(text, {**RECORD, "notes": text}) == Found(text, "notes")
    assert find(quote, {**RECORD, "notes": text}) is None


@pytest.mark.parametrize(
    ("text", "quote"),
    [
        ("日期:2019年5月", "2019年5月"),
        ("nests-2019.csv", "2019"),
        ("Data from 2019.", "Data from 2019"),
    ],
)
def test_a_whole_word_or_number_can_stand_beside_a_mark(text, quote):
    assert find(quote, {**RECORD, "title": text}) == Found(quote, "title")


@pytest.mark.parametrize(
    ("text", "quotes"),
    [
        ("Contact 02-1234-5678 today", ["1234-5678", "5678 today"]),
        ("Write to nests@example.org today", ["example.org", "org today"]),
        ("Write to nests @ example.org today", ["example.org"]),
        ("Write to [email removed] today", ["email removed", "removed"]),
        ("Call [phone number removed] today", ["phone number"]),
        ("It rained today. Call 02-2345-...[truncated]", ["02-2345", "2345"]),
    ],
)
def test_no_part_of_a_contact_is_a_quote(text, quotes):
    record = {**RECORD, "notes": "Today. " + text}
    for quote in quotes:
        assert find(quote, record) is None
    assert find("today", record) == Found("Today", "notes")


def test_the_cut_end_of_a_file_is_no_quote():
    text = "Counted in May. ".ljust(found_facts.MAX_EXCERPT_CHARS - 12, "x")
    file = {**RECORD["files"][1], "read_text": text + "Call 02-2345"}
    record = {**RECORD, "files": [file]}
    assert find("Counted in May", record)
    assert find("02-2345", record) is None
    file["read_text"] = "Call 02-2345"
    assert find("02-2345", record)


def test_the_name_of_a_file_has_no_contact():
    file = {**RECORD["files"][0], "name": "nests by nests@example.org"}
    found = find("the West Marsh team", {**RECORD, "files": [file]})
    assert found
    assert found.file == "nests by"


def test_a_passage_can_come_after_half_a_word():
    assert find("2020 and 2019", {**RECORD, "title": "12020 and 2019"}) is None
    record = {**RECORD, "title": "x2020 and 2019, 2020 and 2019"}
    assert find("2020 and 2019", record) == Found("2020 and 2019", "title")


def test_a_long_passage_is_refused():
    limit = found_facts.MAX_QUOTE_CHARS
    record = {**RECORD, "notes": "鳥" * (limit + 1)}
    assert find("鳥" * limit, record)
    assert find("鳥" * (limit + 1), record) is None


_TEXT = st.text("aB1é ß,Ａ鳥 \u3000", max_size=12)


@settings(max_examples=300)
@given(quote=_TEXT, title=_TEXT, notes=_TEXT)
def test_the_result_always_stands_in_the_named_text(quote, title, notes):
    found = find(quote, {**RECORD, "title": title, "notes": notes})
    if found:
        texts = {"title": title, "notes": notes, "remarks": RECORD["remarks"]}
        assert found.quote in texts[found.place]


def test_only_quotes_for_the_missing_entries_count():
    question = Question(("time", "place"), RECORD)
    quotes = {"time": APRIL, "place": "Atlantis", "licence": "CC BY 4.0"}
    assert question.accepted(quotes) == {"time": Found(APRIL, "notes")}


@pytest.mark.parametrize(
    ("notes", "found"),
    [
        ("施工期間: 108 年 02 月 27 日至 112 年 03 月 31 日", False),
        ("施工期間為 108 年 2 月至 112 年 3 月", False),
        ("108年 6月~109年 8月期間", False),
        ("施工期間的水質監測, 108 年 6 月", True),
    ],
)
def test_the_schedule_of_the_works_is_no_time_of_the_data(notes, found):
    question = Question(("time",), {**RECORD, "notes": notes})
    assert bool(question.accepted({"time": notes})) == found


@pytest.mark.parametrize(
    ("notes", "found"),
    [
        ("03 施工階段附表.pdf", False),
        ("堤防工程_施工前生態檢核", False),
        ("design_stage_2.pdf", False),
        ("施工階段青年志工名冊", False),
        ("堤防 2K+820 護岸工程施工階段", False),
        ("108 年施工階段生態檢核", True),
        ("Construction phase 2019", True),
        ("施工前於民國 112/03/05 採樣", True),
        ("construction_phase_201904.csv", True),
        ("施工階段水質_20190403.csv", True),
        ("1080403 施工前照片", True),
        ("清代河道圖", True),
    ],
)
def test_a_stage_of_a_project_needs_a_year(notes, found):
    question = Question(("time",), {**RECORD, "notes": notes})
    assert bool(question.accepted({"time": notes})) == found


def test_only_the_time_and_the_place_are_kept():
    """The model reads the whole measured question, and we keep less."""
    question = _ask(missing=("time", "place", "process"))
    quotes = {
        "time": APRIL,
        "place": "The boat left from the east bank of Lake Reed.",
        "process": "Counted at dawn",
    }
    asked = []

    def model(prompt, schema, texts):
        asked.append(schema["required"])
        if len(asked) == 1:
            row = {"value": "", "states": "yes"}
            nothing = {**row, "quote": ""}
            found = {item: {**row, "quote": quotes[item]} for item in quotes}
            return dict.fromkeys(question.items, nothing) | found
        return {key: {"about": "data", "states": "yes"} for key in quotes}

    assert question.answer(model).keys() == {"time", "place"}
    assert asked == [[*question.items], [*quotes]]
    assert _question(missing=("process", "licence")) is None


def _question(*, text="Nests on the shore", missing=None, **changes):
    """Seal a record, and return what to ask about it, if anything."""
    record = dataset(
        1,
        **{
            "name": "dataset-one",
            "title": "Lake Reed nests",
            "notes": RECORD["notes"],
            "remarks": "Counted at dawn",
            "keywords": ["birds"],
            "license_id": "notspecified",
            "resources": [
                {
                    "id": RESOURCE_UUID,
                    "name": "nests.pdf",
                    "description": "All counts",
                    "format": "PDF",
                }
            ],
            **changes,
        },
    )
    kind = record["resources"][0]["format"]
    files = [resource_enrichment(kind=kind, text=text)] if text else []
    files = {record["id"]: files}
    with closing(SealedCatalogFixture([record], files=files)) as built:
        bundle = built.bundle
    key = record["id"]
    document, metadata = bundle.by_id[key], bundle.condition_metadata[key]
    result = completeness(document, metadata, bundle.display[key])
    if missing is not None:
        result["missing"] = missing
    return found_facts.question(bundle, key, result)


def _ask(**changes):
    question = _question(**changes)
    assert question
    return question


def test_the_model_gets_the_texts_of_the_record():
    question = _ask()
    assert question.items == tuple(fact_question.ITEMS)
    assert question.record == {
        "title": "Lake Reed nests",
        "notes": RECORD["notes"],
        "remarks": "Counted at dawn",
        "process_step": "",
        "keywords": ["birds"],
        "files": [
            {
                "name": "nests.pdf",
                "description": "All counts",
                "format": "PDF",
                "read_text": "Nests on the shore",
                "columns": "",
            }
        ],
    }
    given = _ask(process_step="On foot")
    assert given.record["process_step"] == "On foot"
    assert "process" not in given.items


def test_column_names_stay_apart_from_the_text_of_a_file():
    file = {"id": RESOURCE_UUID, "name": "nests.csv", "format": "CSV"}
    question = _ask(resources=[file])
    [file] = question.record["files"]
    assert file["read_text"] == ""
    assert file["columns"]
    assert question.accepted({"time": file["columns"]}) == {}
    # The site knows the contents of such a file, so nobody asks for them.
    assert "contents" in _ask().items
    assert "contents" not in question.items


def test_nobody_asks_about_given_entries_or_long_records():
    assert "licence" not in _ask(license_id="cc-by").items
    assert _question(missing=()) is None
    assert _question(missing=("tags", "notes")) is None
    room = found_facts.MAX_RECORD_CHARS - len(
        json.dumps(_ask().record, ensure_ascii=False)
    )
    notes = RECORD["notes"] + " " + "x" * (room - 1)
    assert _question(notes=notes)
    assert _question(notes=notes + "x") is None


@pytest.mark.parametrize(
    "changes",
    [
        {"title": "Lake Reed nest"},
        {"notes": RECORD["notes"] + " Later, too."},
        {"remarks": "Counted at noon"},
        {"keywords": ["bird"]},
        {"license_id": "cc-by"},
    ],
    ids=lambda changes: next(iter(changes)),
)
def test_a_changed_record_loses_its_answer(changes):
    assert _ask(**changes).digest() != _ask().digest()


def test_another_question_or_model_loses_the_answers(monkeypatch):
    digest = _ask().digest()
    assert _ask().digest() == digest
    assert _ask(text="").digest() != digest
    for module, name, value in (
        (found_facts, "MODEL_SHA", "a" * 64),
        (fact_question, "_PROMPT", "{items}"),
        (fact_question, "_CHECK", "{items}"),
        (fact_question, "MAX_QUOTE_CHARS", 100),
        (fact_question, "ITEMS", dict.fromkeys(fact_question.ITEMS, "")),
    ):
        with monkeypatch.context() as patch:
            patch.setattr(module, name, value)
            assert _ask().digest() != digest

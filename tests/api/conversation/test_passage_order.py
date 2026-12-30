"""Keep the reader's quote apart from the order used to rank a table."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from depositarai.api.conversation import file_quotes
from depositarai.api.conversation.wire.types import ShownRecord
from tests.support.dataset_fixtures import in_memory

from .fixtures.quotes import PONDS, entry


@pytest.fixture
def table(monkeypatch, tmp_path):
    row = entry(
        "dataset-1", 1, "survey.csv", "CSV", ["site", "waterTempC", "depth"]
    )
    row["context"]["csv_layout"] = {"column_count": 7}
    files = {PONDS: [(row["context"], row["index_text"])]}
    monkeypatch.setattr(file_quotes, "file_texts", lambda *_: files)
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    monkeypatch.setattr(file_quotes, "kept_forms", lambda *_: ())
    translate = AsyncMock(return_value=("water temperature",))
    monkeypatch.setattr(file_quotes, "topic_forms", translate)
    record = ShownRecord(rank=1, dataset_id=PONDS, title="Ponds")
    turn = SimpleNamespace(
        settings=SimpleNamespace(
            bundle_path=tmp_path,
            manifest_sha256="a" * 64,
            rerank_enabled=False,
        ),
        request=SimpleNamespace(state=SimpleNamespace(time=None)),
    )

    def rank(question):
        passages = asyncio.run(
            file_quotes.best_passages(turn, [record], question, float("inf"))
        )
        return passages[0]

    return rank, translate, files[PONDS]


def test_only_a_large_foreign_list_needs_a_new_translation(table):
    rank, translate, files = table
    question = "水溫"
    assert rank(question).for_reranker == "site、waterTempC、depth"
    translate.assert_not_called()
    files.extend(files * file_quotes.MAX_RANKED)
    assert rank(question).for_reranker == "waterTempC、site、depth"
    translate.assert_awaited_once()


def test_column_words_and_the_number_of_missing_names(table):
    rank, _, files = table
    context, _ = files[0]
    context["columns"][0] = "site@sample.test"
    passage = rank("water temperature")
    assert passage.quote.text == "[e-mail removed]、waterTempC、depth"
    assert passage.for_reranker == "waterTempC、[e-mail removed]、depth"
    assert "7 columns" in file_quotes._unnamed_columns([passage], True)
    assert "names of 3" in file_quotes._unnamed_columns([passage], True)


def test_a_full_header_stays_short_enough_without_its_contacts(table):
    rank, _, files = table
    context, _ = files[0]
    names = ["waterTempC", *["x" * 65] * 30, "y" * 70 + " tel 02-2789-0000"]
    context |= {"columns": names, "csv_layout": {"column_count": 32}}
    passage = rank("water temperature")
    assert passage.quote.text == "、".join(names[:-1])
    note = "“survey.csv” has 32 columns. This site has the names of 31."
    assert note in file_quotes._unnamed_columns([passage], True)
    context["columns"] = names[-1:]
    with pytest.raises(IndexError):
        rank("water temperature")


def test_the_reranker_also_reads_prose(table):
    rank, _, files = table
    row = entry("dataset-1", 2, "survey.pdf", "PDF", "Water depth.")
    files[:] = [(row["context"], row["index_text"])]
    passage = rank("depth")
    assert passage.for_reranker == passage.quote.text
    assert "depth" in passage.quote.text

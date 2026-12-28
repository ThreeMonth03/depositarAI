"""Which passages reach the model when there are more than it can read."""

import pytest

from depositarai.api.conversation import file_quotes
from depositarai.api.conversation.wire.types import ShownRecord

from . import test_file_quotes
from .test_file_quotes import BATS, PONDS, entry

settings = test_file_quotes.settings


def passages(settings, monkeypatch, rows, question, *, other=(), forms=()):
    files = {}
    records = {}
    for number, (key, title, name, kind, content) in enumerate(rows, 1):
        row = entry(f"dataset-{key[-1]}", number, name, kind, content)
        files.setdefault(key, []).append((row["context"], row["index_text"]))
        records[key] = ShownRecord(rank=number, dataset_id=key, title=title)
    monkeypatch.setattr(file_quotes, "file_texts", lambda *_: files)
    found = file_quotes._read(settings, list(records.values()))
    return file_quotes._rank(found, question, set(other), forms)


@pytest.mark.parametrize(
    ("title", "name", "kind", "question"),
    [
        ("Rain", "survey", "PDF", "Rain"),
        ("Survey", "rain", "PDF", "Rain"),
        ("Survey", "survey", "CSV", "CSV"),
        ("Survey", "survey", "CSV", "Which columns?"),
    ],
)
def test_a_label_can_rank_a_file_without_matching_its_content(
    settings, monkeypatch, title, name, kind, question
):
    content = ["date"] if kind == "CSV" else "date"
    rows = [
        (PONDS, "Survey", "survey", "PDF", "station"),
        (BATS, title, name, kind, content),
    ]
    ranked = passages(settings, monkeypatch, rows, question)
    assert [p.quote.dataset_id for p in ranked] == [BATS, PONDS]
    assert not any(p.shared for p in ranked)


def test_two_files_with_the_same_name_each_offer_a_passage(
    settings, monkeypatch
):
    rows = [
        (PONDS, "Rain", "report.pdf", "PDF", "Water depth. " * 100),
        (PONDS, "Rain", "report.pdf", "PDF", "A map of the stations."),
    ]
    ranked = passages(settings, monkeypatch, rows, "water depth")
    first, second = file_quotes._select(ranked, 2)
    assert first.quote.file.url != second.quote.file.url
    assert second.quote.text == "A map of the stations."


def test_only_the_other_language_gets_the_translation(settings, monkeypatch):
    rows = [
        (PONDS, "Rain", "one", "PDF", "The 河川 station."),
        (PONDS, "Rain", "two", "PDF", "河川的水位"),
        (PONDS, "Rain", "three", "PDF", "河川的 water depth"),
    ]
    ranked = passages(
        settings,
        monkeypatch,
        rows,
        "water depth",
        other=(1, 2),
        forms=("河川",),
    )
    assert [p.quote.file.name for p in ranked] == ["one", "three", "two"]
    assert [p.shared for p in ranked] == [False, True, True]
    first, second = file_quotes._select(ranked, 2, by_words=True)
    assert (first.quote.file.name, second.quote.file.name) == ("one", "three")


def test_a_column_cannot_quote_a_contact_number(settings, monkeypatch):
    rows = [(PONDS, "Rain", "one", "CSV", ["site", "02-1234-5678"])]
    [passage] = passages(settings, monkeypatch, rows, "site")
    assert "1234" not in passage.quote.text

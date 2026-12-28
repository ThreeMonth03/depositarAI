"""Check the table against the program that writes it."""

from depositarai.operations.shared.paths import repository_root
from scripts.data import build_territory_names as builder


def test_the_table_is_wrapped_as_its_builder_wraps_it():
    names = []
    for folder in ("en", "zh-TW"):
        path = repository_root() / builder.TARGET / folder / "territories.txt"
        source = path.read_text(encoding="utf-8")
        table = source.partition(builder.START)[2].partition(builder.END)[0]
        table = table.rstrip()
        labels = table.replace("\n", "|").split("|")
        assert builder.wrapped(labels) == table
        names.extend(labels)
    assert len(names) > 500

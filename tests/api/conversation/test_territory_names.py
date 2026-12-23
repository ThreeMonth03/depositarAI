"""Check the table against the program that writes it."""

from depositarai.operations.shared.paths import repository_root
from scripts.data import build_territory_names as builder


def test_the_table_is_wrapped_as_its_builder_wraps_it():
    source = (repository_root() / builder.TARGET).read_text(encoding="utf-8")
    table = source.partition(builder.START)[2].partition('\n"""')[0]
    names = table.replace("\n", "|").split("|")
    assert builder.wrapped(names) == table
    assert len(names) > 500

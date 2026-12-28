"""Read the words of a value from the language folders."""

import re
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from depositarai.catalog import names


@pytest.fixture
def words(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(names, "WORDS", tmp_path)
    (tmp_path / "en").mkdir()
    (tmp_path / "zh-TW").mkdir()
    return tmp_path


@pytest.mark.parametrize(
    ("content", "error"),
    [
        ("", "expected a table of names"),
        ("# no names\n", "expected a table of names"),
        ('[other]\nnames = ["blue"]\n', "[other] unknown value"),
        ('first = "blue"', "[first] expected names"),
        ("[first]\n", "[first] expected names"),
        ('[first]\nmatch = "blue"\nmiss = "red"', "[first] expected names"),
        ("[first]\nnames = []\n", "[first] names: expected a list of names"),
        ('[first]\nnames = "blue"', "[first] names: expected a list of names"),
        ('[first]\nnames = [""]\n', "[first] names: expected a name"),
        ("[first]\nnames = [1]\n", "[first] names: expected a name"),
        ('[first]\nwrong = ["blue"]\n', "[first] wrong: unknown name kind"),
        (
            '[first]\nnames = ["blue"]\n[second]\nnames = ["BLUE"]\n',
            "[second] names: duplicate name",
        ),
        (
            '[first]\nnames = ["blue"]\n[second]\nnames = [\n'
            '    "green",\n    "Blue",\n]\n',
            "[second] names: duplicate name",
        ),
    ],
)
def test_rejects_bad_names_at_their_source(
    words: Path, content: str, error: str
):
    (words / "en/colour.toml").write_text(content, encoding="utf-8")
    with pytest.raises(
        ValueError, match=r"en/colour\.toml, line \d+: " + re.escape(error)
    ):
        names.read_names("colour", {"first", "second"})


def test_missing_field(words: Path):
    assert names.read_names("colour", {"first"}) == {"names": {}}


def test_broken_toml_keeps_the_parser_message(words: Path):
    path = words / "en" / "colour.toml"
    path.write_text('[first]\nnames = ["blue" ?\n', encoding="utf-8")
    with pytest.raises(ValueError, match=r"en/colour\.toml: .*line 2"):
        names.read_names("colour", {"first"})


def test_a_second_folder_cannot_reassign_a_name(words: Path):
    for folder, value, name in (
        ("en", "first", "blue sky"),
        ("zh-TW", "second", "ＢＬＵＥ-sky"),
    ):
        path = words / folder / "colour.toml"
        path.write_text(f'[{value}]\nnames = ["{name}"]\n', encoding="utf-8")
    error = "zh-TW/colour.toml, line 2: [second] names: duplicate name"
    with pytest.raises(ValueError, match=re.escape(error)) as exc:
        names.read_names("colour", {"first", "second"})
    assert "ＢＬＵＥ-sky" in str(exc.value)
    assert "en/colour.toml" in str(exc.value)


def test_a_format_alias_cannot_take_the_name_of_a_code(words: Path):
    path = words / "en" / "format.toml"
    path.write_text('[PDF]\nnames = ["csv"]\n', encoding="utf-8")
    error = "en/format.toml, line 2: [PDF] names: duplicate name"
    with pytest.raises(ValueError, match=re.escape(error)):
        names.read_names("format", {"CSV", "PDF"}, reserved={"CSV"})


def test_one_folder_can_add_a_name_without_changing_the_reader(words: Path):
    path = words / "en" / "colour.toml"
    path.write_text('[first]\nnames = ["blue"]\n', encoding="utf-8")
    assert names.read_names("colour", {"first"}) == {
        "names": {"blue": ("first",)}
    }
    path = words / "zh-TW" / "colour.toml"
    path.write_text('[first]\nnames = ["藍色"]\n', encoding="utf-8")
    assert names.read_names("colour", {"first"}) == {
        "names": {"blue": ("first",), "藍色": ("first",)}
    }


TOWNS = ("大里", "大", "大里溪", "里", "a-b", "a", "]", "^c")


@given(st.lists(st.sampled_from([*TOWNS, " ", "溪"])).map("".join))
def test_one_of_reads_the_same_names_as_a_plain_list(text: str):
    longest_first = sorted(TOWNS, key=len, reverse=True)
    plain = "|".join(map(re.escape, longest_first))
    assert re.findall(names.one_of(TOWNS), text) == re.findall(plain, text)


def test_shared_name_keeps_one_value(words: Path):
    for folder, name in (("en", "blue sky"), ("zh-TW", "ＢＬＵＥ-sky")):
        (words / folder / "colour.toml").write_text(
            f'[first]\nnames = ["{name}"]\n', encoding="utf-8"
        )
    assert names.read_names("colour", {"first"}) == {
        "names": {"blue sky": ("first",)}
    }

"""Try the settings of a site on invented datasets, as an operator does."""

import json
import os
import subprocess
import sys

import pytest

from depositarai.operations.deployment import try_fields as command
from depositarai.operations.deployment.install import catalog
from depositarai.operations.metadata_sync import ckan
from depositarai.site import read_site
from tests.support.ckan import dataset

SITE = """
site:
  address: https://CKAN.example.org/data/
  name: {zh: 開放資料, en: Open Data}
"""


@pytest.fixture
def save(tmp_path):
    def files(rows, settings, count=None):
        count = len(rows) if count is None else count
        page = {"success": True, "result": {"count": count, "results": rows}}
        (tmp_path / "site.yaml").write_text(settings)
        (tmp_path / "datasets.json").write_text(json.dumps(page))
        return [str(tmp_path / n) for n in ("site.yaml", "datasets.json")]

    yield files
    assert len(list(tmp_path.iterdir())) == 2


@pytest.fixture
def try_fields(save, monkeypatch, capsys):
    def restart(*_):
        # The new process reads the site when it loads these modules.
        site = read_site(os.environ["DEPOSITAR_SITE"].encode())
        for module in (command, ckan, catalog):
            monkeypatch.setattr(module, "SITE", site)
        raise SystemExit(command.main())

    def run(rows, settings=SITE, *, count=None):
        files = save(rows, settings, count)
        monkeypatch.setattr(sys, "argv", ["depositarai.py", *files])
        monkeypatch.setenv("DEPOSITAR_SITE", "")
        with pytest.raises(SystemExit) as ended:
            raise SystemExit(command.main())
        # A long line goes on in the next one.
        text = " ".join("".join(capsys.readouterr()).split())
        return ended.value.code, text

    # It finds neither Helm nor kubectl.
    monkeypatch.setenv("PATH", "/nonexistent")
    monkeypatch.setattr(os, "execv", restart)
    return run


def test_the_real_program_says_the_same(save, try_fields):
    rows = [dataset(1), dataset(2), dataset(3, type="info")]
    settings = SITE + "  fields: {title: titel}"
    ended = subprocess.run(
        [
            sys.executable,
            "scripts/depositarai.py",
            "try-fields",
            *save(rows, settings),
        ],
        # The coverage of the tests needs the other variables.
        env={**os.environ, "PATH": "/nonexistent", "DEPOSITAR_SITE": ""},
        capture_output=True,
        text=True,
        check=False,
    )
    text = " ".join((ended.stdout + ended.stderr).split())
    assert "Traceback" not in text
    assert (ended.returncode, text) == try_fields(rows, settings)


def test_it_counts_usable_values_and_names_their_paths(try_fields):
    site = """
  types: [info]
  fields:
    title: [title_translated.en, title]
    notes: extras.abstract
    language: resources.language
    start_time: extras.from
    spatial: extras.area
"""
    area = json.dumps({"type": "Point", "coordinates": [121, 25]})
    rows = [
        dataset(
            1,
            type="info",
            title_translated={"en": "Trees"},
            extras=[
                {"key": "abstract", "value": "All trees"},
                {"key": "from", "value": "2020-05-01T12Z"},
                {"key": "area", "value": area},
            ],
            resources=[{"language": "eng"}],
        ),
        dataset(
            2,
            title_translated={"en": " "},
            extras=[
                {"key": "abstract", "value": "<p></p>"},
                {"key": "from", "value": "1/5/2020"},
                {"key": "area", "value": "Taipei"},
            ],
            resources=[{"language": "zho", "state": "deleted"}],
            keywords=["trees"],
        ),
        dataset(3, extras=[{"key": "area", "value": {}}], language="eng"),
    ]
    status, text = try_fields(rows, SITE + site)
    assert status == 0
    assert text.startswith("The search would take 3 of 3 datasets. This is")
    lost = "1 other can't be read."
    for line in (
        "title 1 from title_translated.en, 2 from title notes",
        f"notes 1 from extras.abstract. {lost}",
        "remarks 0 from remarks keywords 1 from keywords language",
        "language 1 from resources.language data_type",
        f"start_time 1 from extras.from. {lost}",
        f"spatial 1 from extras.area. {lost}",
    ):
        assert line in text


@pytest.mark.parametrize(
    ("start", "end", "start_says", "end_says"),
    [
        ("1/1/2020", "2020", "read", "used, because the other date can't be"),
        # Some sites write the year 1 for "no date".
        ("0001-01-01T00:00:00", None, "read", None),
        ("2021", "2020", *["used, because the period ends before it"] * 2),
    ],
)
def test_it_says_what_is_wrong_with_a_date(
    try_fields, start, end, start_says, end_says
):
    site = SITE + "  fields: {start_time: [begin, start_time]}"
    good = dataset(2, start_time="2020", end_time="2021")
    _, text = try_fields([dataset(1, begin=start, end_time=end), good], site)
    lost = ". 1 other can't be "
    starts = "start_time 0 from begin, 1 from start_time" + lost + start_says
    ends = lost + end_says if end_says else " created_time"
    assert starts in text
    assert "end_time 1 from end_time" + ends in text


def test_it_lists_the_fields_that_nothing_reads(try_fields):
    site = """
  fields: {title: title_translated.en, spatial: extras.area}
"""
    file = {"id": "a", "language": "eng", "position": 0}
    rows = [
        dataset(
            number,
            title_translated={"en": "Trees", "fr": "Arbres"},
            themes=["trees"] if number < 3 else [],
            # The catalog reads this one, although no setting names it.
            doi="10.1000/182",
            owner_org="parks",
            organization={"id": "parks", "approval_status": "approved"},
            extras=[
                {"key": "area", "value": "Taipei"},
                {"key": "area code", "value": "100"},
                {"key": "from", "value": "2020"},
                {"key": "to", "value": " "},
                # The state of the entry itself isn't shown.
                {"key": "state", "value": "Ohio", "state": "active"},
            ],
            resources=[file, {**file, "id": "b"}],
            # Nobody can write these as a path, or may read them here.
            a={"b": {"c": {"d": {"e": {"f": 1}}}}},
            **{"x" * 101: 1, "jo@example": 1, "with.dot": 1},
            **{f"f{n}": n for n in range(number)},
        )
        for number in range(1, 15)
    ]
    status, text = try_fields(rows, SITE + site)
    assert status == 0
    _, found, text = text.partition("into site.fields: ")
    assert found
    # The site's own title counts here, because a path has replaced it.
    all_have = "extras.from, extras.state, f0, resources.language, title, "
    assert text.startswith(f"14 {all_have}title_translated.fr 13 f1 12 f2 ")
    assert text.endswith(" 3 f11 2 f12, themes 1 f13")


def test_it_finds_an_additional_field_only_by_its_key(try_fields):
    entry = {"id": "a", "key": "state", "value": "Ohio", "state": "active"}
    rows = [dataset(1, extras=[entry])]
    _, text = try_fields(rows, SITE + "  fields: {remarks: extras.id}")
    assert "remarks 0 from extras.id" in text
    assert text.endswith(" 1 extras.state")
    _, text = try_fields(rows, SITE + "  fields: {remarks: extras.state}")
    assert "remarks 1 from extras.state" in text
    assert "doesn't read" not in text


def test_it_says_how_many_fields_the_list_leaves_out(try_fields):
    names = [f"f{n}" for n in range(10, 73)]
    rows = [dataset(1, **dict.fromkeys(names, 1)), dataset(2, z=1)]
    _, text = try_fields([*rows, dataset(3, z=1)])
    _, _, text = text.partition("into site.fields: ")
    assert text.startswith("2 z 1 f10, f11, ")
    assert text.endswith(
        " f68 Fields that are as rare or rarer, and not shown here: 4."
    )


def test_a_refused_uppercase_id_does_not_supply_fields(try_fields):
    upper = "ABCDEF12-0000-4000-8000-000000000001"
    refused = dataset(1, type="info", id=upper)
    _, text = try_fields([refused, dataset(2)])
    assert text.startswith("The search would take 1 of 2 datasets.")


def test_it_says_why_datasets_are_refused_and_what_helps(try_fields):
    kinds = ["jo@example", *["info"] * 2]
    rows = [dataset(n, type=kind) for n, kind in enumerate(kinds)]
    tags = [{"name": f"tag {n}"} for n in range(129)]
    rows += [dataset(3, tags=tags), dataset(4, keywords=["trees", ""])]
    rows += [dataset(5, language=["eng"] * 129), dataset(6)]
    status, text = try_fields(rows)
    assert status == 1
    _, _, text = text.partition("take 1 of 7 datasets. It would refuse the ")
    link = "See https://ckan.example.org/data/dataset/" + dataset(0)["id"][:-1]
    assert text.startswith(
        "rest: 3 every dataset must have type=dataset. Add their type to "
        "site.types if you want them: info (2), others that can't stand there "
        "(1). "
        f"{link}0 1 tags exceeds its item limit. No setting helps, only a "
        f"change in CKAN. {link}3 1 keywords item must not be empty "
        "after normalization. Write the path to a text into "
        "site.fields.keywords, even if your site uses the same name. "
        f"{link}4 1 language exceeds "
        "its item limit. Write the path to a shorter value into "
        f"site.fields.language. {link}5 This is how many of the 1 datasets"
    )
    named = SITE + "  fields: {keywords: keywords}"
    assert "keywords 1 from keywords language" in try_fields(rows, named)[1]


@pytest.mark.parametrize(
    ("refused", "taken", "why"),
    [
        (5, 0, "CKAN returned an empty snapshot"),
        (6, 200, "Too many invalid CKAN records."),
        (6, 594, None),
    ],
)
def test_it_ends_with_an_error_if_the_copy_would_stop(
    try_fields, refused, taken, why
):
    rows = [dataset(n, type="info") for n in range(refused)]
    rows += [dataset(n) for n in range(refused, refused + taken)]
    status, text = try_fields(rows)
    assert f"The search would take {taken} of {len(rows)} datasets." in text
    if why is None:
        assert status == 0
        assert "stop" not in text
    else:
        assert status == 1
        assert f"The copy would stop with these settings. {why}" in text


@pytest.mark.parametrize(
    ("rows", "settings", "says"),
    [
        (
            [dataset(1), dataset(2, private=True)],
            SITE,
            f"stop at the dataset {dataset(2)['id']}. Each dataset needs an "
            "ID from CKAN, private: false",
        ),
        ([dataset(id="jo@example")], SITE, "at the dataset without an ID. "),
        ([dataset(type="jo@example")], SITE, "=dataset. No setting helps, "),
        ([dataset()] * 2, SITE, "would stop: CKAN IDs are repeated"),
        ([dataset(notes="x" * 8 * 1024**2)], SITE, "larger than 8 MiB, "),
        ([{"title": "Trees"}], SITE, "datasets.json: expected the reply"),
        ("trees", SITE, "datasets.json: expected the reply"),
        ([], SITE + "  fields: {titel: name}", "unknown field 'titel'"),
        ([], SITE + SITE, "site stands twice"),
        ([], "- site", "site.yaml: expected settings such as `site:`"),
    ],
)
def test_wrong_input_ends_without_a_report(try_fields, rows, settings, says):
    status, text = try_fields(rows, settings)
    assert status == 1
    assert says in text
    assert "@" not in text


@pytest.mark.parametrize(
    ("rows", "count", "says"),
    [
        ([dataset()], 0, "incomplete or oversized CKAN page"),
        ([dataset()], 10_001, "Set site.filter to select at most 10000."),
        ([], 1, "CKAN reported remaining datasets on an empty page"),
    ],
)
def test_the_number_in_the_page_counts(try_fields, rows, count, says):
    status, text = try_fields(rows, count=count)
    assert status == 1
    assert text.startswith("The copy would stop: ")
    assert says in text


def test_a_lost_title_stops_it_as_it_stops_the_installation(try_fields):
    site = SITE + "  fields: {title: titel}"
    status, text = try_fields([dataset(1), dataset(2)], site)
    assert status == 1
    link = "https://ckan.example.org/data/dataset/" + dataset(1)["id"]
    assert text.endswith(
        f"WARNING: title: 2 of 2 lost a value. Example: {link} "
        "site.fields.title removed the title of more than half the datasets."
    )


@pytest.mark.parametrize(
    ("changes", "usable"),
    [
        (
            {"language": ["eng"], "data_type": ["map"]},
            {"language", "data_type"},
        ),
        # A condition can't show a link or markup as a label.
        ({"language": ["https://example.org/eng"]}, set()),
        ({"language": ["<b>English</b>"]}, set()),
        (
            {"start_time": "2020", "end_time": "2021"},
            {"start_time", "end_time"},
        ),
        ({"start_time": "2022", "end_time": "2021"}, set()),
        ({"start_time": "2020", "end_time": "31/12/2021"}, set()),
        ({"created_time": "2020-05"}, {"created_time"}),
        ({"created_time": "May 2020"}, set()),
    ],
)
def test_the_search_can_use_a_value(changes, usable):
    found = catalog.usable_fields(dataset(1, **changes))
    assert found & changes.keys() == usable


def test_a_dataset_can_itself_have_fields_named_key_and_value(try_fields):
    row = dataset(
        1,
        key="theme",
        value="trees",
        area="north",
        details={"key": "text", "value": "notes", "abstract": "trees"},
        extras=[{"key": "source", "value": "archive"}],
    )
    status, text = try_fields([row])
    assert status == 0
    assert text.endswith(
        "1 area, details.abstract, details.key, details.value, "
        "extras.source, key, value"
    )

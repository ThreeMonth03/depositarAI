"""The years in the labels of files, from the catalog to the card."""

import runpy
from dataclasses import replace

import pytest

from depositarai.api.retrieval.file_years import period_links
from depositarai.api.retrieval.results import card_fields
from depositarai.catalog import coverage
from depositarai.catalog.build import identity
from depositarai.catalog.coverage import filename_years
from depositarai.conditions.predicates import condition_fields
from depositarai.conditions.query import validate_conditions
from depositarai.operations.deployment.refresh.export import write_copy
from depositarai.operations.metadata_sync.comparison import compare
from tests.api.retrieval.test_index_fields import time_filters
from tests.support.dataset_fixtures import classify
from tests.support.sealed_catalog_fixture import (
    SealedCatalogFixture,
    _record,
    evaluate,
    indexed_documents,
)

LABELS = ("111年5月豪雨_114年7月", "109至112年度", "創校110年", "v2018a")


@pytest.fixture
def catalog(monkeypatch):
    """Build a catalog with one dataset of 2019."""
    built = []

    def make(version=identity.RECIPE_VERSION, **changes):
        row = _record(1, "rainfall")
        row |= {"start_time": "2019", "end_time": "2019"}
        row["resources"] = [
            {
                "id": f"file-{number}",
                "name": label,
                "format": "CSV",
                # The name under which it is saved can hold any date.
                "url": "https://example.test/2024.csv",
            }
            for number, label in enumerate(LABELS)
        ]
        row |= changes
        monkeypatch.setattr(identity, "RECIPE_VERSION", version)
        built.append(SealedCatalogFixture([row]))
        return built[-1]

    yield make
    for each in built:
        each.close()


@pytest.mark.parametrize("version", [6, 7])
def test_filter_card_and_offline_copy_agree(catalog, version):
    built = catalog(version)
    [document] = built.bundle.documents
    key = document["dataset_id"]
    facts = built.bundle.condition_metadata[key]
    named = (2020, 2022, 2023, 2025) if version == 7 else ()
    assert facts["file_years"] == named
    [(flat, _)] = indexed_documents(built.bundle)
    path = built.path.parent / "catalog.sqlite"
    write_copy(built.path, built.bundle.condition_metadata, set(), path)
    reader = runpy.run_path("skills/ckan-catalog/catalog.py")
    reader["read_catalog"].__globals__["DB"] = path
    [item] = reader["read_catalog"]()[2]
    for year in range(2018, 2027):
        expected = "unknown" if year in named else "outside"
        if year == 2019:
            expected = "match"
        period = {"start": str(year), "end": str(year)}
        [(condition, filters)] = time_filters([period])
        assert classify(condition_fields(facts), condition) == expected
        for query in filters:
            assert evaluate(query, flat) is (expected != "outside")
        assert (
            reader["overlap"]((year, year), item)
            is ({"match": True, "unknown": None, "outside": False}[expected])
        )
        card = card_fields(
            document,
            facts,
            built.bundle.display[key],
            wanted_formats=None,
            interval=validate_conditions(condition)["time"],
        )
        assert card.get("presentation", {}).get("filename_years", []) == (
            [year] if expected == "unknown" else []
        )


def test_the_refresh_sees_what_the_new_recipe_reads(catalog):
    changes = compare(catalog(6).bundle, catalog(7).bundle)
    assert changes["status"] == "review_required"
    [changed] = changes["changed"]
    assert changed["fields"] == ["file_years"]


@pytest.mark.parametrize(
    ("version", "years"),
    [(6, [2020, 2023, 2024]), (7, [2020, 2022, 2023, 2024, 2025])],
)
@pytest.mark.parametrize("period", [None, {"start": "2022", "end": "2022"}])
def test_a_card_reads_labels_as_its_catalog_does(
    catalog, version, years, period
):
    """2024 comes from the link. A range was on the card before recipe 7."""
    built = catalog(version, start_time="", end_time="")
    [document] = built.bundle.documents
    key = document["dataset_id"]
    facts = built.bundle.condition_metadata[key]
    card = card_fields(
        document,
        facts,
        built.bundle.display[key],
        wanted_formats=None,
        interval=(
            validate_conditions({"time": period})["time"] if period else None
        ),
    )
    assert card["presentation"]["filename_years"] == years
    assert set(facts["file_years"]) == (
        set(years) - {2024} if version == 7 else set()
    )


@pytest.mark.parametrize(
    ("label", "years"),
    [
        ("民國111年及112年", (2022, 2023)),
        ("民國112年及111年", (2022, 2023)),
        ("水位111年與民國112年", (2022, 2023)),
        ("民國111年5月至112年", (2022, 2023)),
        ("民國111年、110年和109年", (2020, 2021, 2022)),
        ("民國98年及99年", (2009, 2010)),
        # A count stays a count, and nothing here says that 110 is a year.
        ("民國111年及100年來", (2022,)),
        ("創校110年及合作109年", ()),
        ("民國98年,99年", (2009, 2010)),
        ("民國111年及合作109年", (2022,)),
        ("民國38年度、39年度", (1950,)),
        ("民國111年及112年_2019.csv", (2019, 2022, 2023)),
    ],
)
def test_a_sure_year_settles_the_year_joined_to_it(label, years):
    assert filename_years([label], "2025-08-01") == years


def test_a_link_can_match_one_of_several_years_in_the_label():
    file = {"name": LABELS[0], "format": "PDF", "url": "https://example.test"}
    period = {"start": "2022", "end": "2022"}
    interval = validate_conditions({"time": period})["time"]
    assert period_links([file], "2025-08-01", interval) == [file]


def test_a_year_after_the_next_one_is_a_plan():
    # Nothing counts without a date.
    assert filename_years(list(LABELS), "2021-08-01") == (2020, 2022)
    assert filename_years(list(LABELS), None) == ()
    assert filename_years(["民國111年", "2021.csv"], "unknown") == ()


def test_another_site_reads_only_years_of_four_digits(monkeypatch):
    other = replace(coverage.SITE, address="https://open.example.org")
    monkeypatch.setattr(coverage, "SITE", other)
    labels = [*LABELS, "2021.csv"]
    assert filename_years(labels, "2025-08-01") == (2021,)

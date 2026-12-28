from unittest.mock import patch

from hypothesis import example, given
from hypothesis import strategies as st

from depositarai.api.retrieval.card_presentation import card_presentation
from depositarai.api.shared.catalog import catalog_display_metadata
from depositarai.catalog import presentation
from depositarai.catalog.presentation import repeated_descriptions
from tests.support.sealed_catalog_fixture import SealedCatalogFixture, _record


def test_repetition_counts_unrelated_datasets_once_per_publisher():
    rows = []
    for number, title in enumerate(
        ["River salinity", "Bird counts", "Bus routes", "Soil pH"]
    ):
        row = _record(number, f"d-{number}")
        row.update(title=title, notes="")
        if number == 3:
            row["organization"]["id"] = "other"
        file = row["resources"][0]
        file.update(description="下載本資料集")
        row["resources"].append(
            dict(file, id=f"copy-{number}", description="下載本資料集。")
        )
        if number == 0:
            row["resources"].append(
                dict(file, id="local", description="河口逐日鹽度")
            )
        rows.append(row)
    built = SealedCatalogFixture(rows)
    try:
        display = catalog_display_metadata(built.path, built.manifest_sha256)
        texts = []
        for document in built.bundle.documents:
            card = card_presentation(
                document,
                display[document["dataset_id"]],
                {"status": "absent", "start": None, "end": None},
            )
            texts.append(
                [f["text"] for f in card.get("file_descriptions", [])]
            )
        assert texts == [["河口逐日鹽度"], [], [], ["下載本資料集。"]]
    finally:
        built.close()


def _marks(titles):
    rows = [
        {
            "dataset_id": f"d-{index:04d}",
            "organization": {"id": "lab"},
            "title": title,
            "resources": [{"description": "Download the report"}],
        }
        for index, title in enumerate(titles)
    ]
    return set(repeated_descriptions(rows, 6))


def test_a_shared_subject_needs_at_most_one_intersection_per_title():
    class Terms(frozenset):
        comparisons = 0

        def __and__(self, other):
            Terms.comparisons += 1
            return super().__and__(other)

    titles = [f"River salinity station site{i}" for i in range(100)]
    with patch.object(presentation, "frozenset", Terms, create=True):
        assert not _marks(titles)
    assert Terms.comparisons <= len(titles)
    assert len(_marks([*titles, "Bird counts", "Bus routes"])) == 102


def test_a_combined_title_cannot_unmark_183_editions():
    subjects = ["River salinity", "Bird counts", "Bus routes"]
    titles = [
        f"{subject} {year}"
        for year in range(1960, 2021)
        for subject in subjects
    ]
    assert len(_marks(titles)) == 183
    combined = " ".join(subjects)
    assert len(_marks([combined, *titles])) == 184
    assert len(_marks([*titles, combined])) == 184


_title = st.sets(
    st.sampled_from(["river", "bird", "bus", "soil", "rain", "lake"]),
    min_size=1,
).map(" ".join)


@given(st.lists(_title, max_size=12), _title)
@example(["river", "bird", "bus"], "river bird bus")
def test_an_added_title_preserves_every_existing_mark(titles, added):
    before = _marks(titles)
    after = _marks([added, *titles])
    assert len(after) == len(_marks([*titles, added]))
    assert len(after) == len(_marks([*reversed(titles), added]))
    # The inserted record takes d-0000. Count changes on the old IDs.
    changed = sum(
        (f"d-{index:04d}" in before) != (f"d-{index + 1:04d}" in after)
        for index in range(len(titles))
    )
    assert changed == (len(titles) if after and not before else 0)
    if before:
        assert len(after) == len(before) + 1


def test_the_third_subject_can_mark_a_whole_series():
    titles = ["River salinity"] * 182 + ["Bird counts"]
    assert not _marks(titles)
    assert len(_marks([*titles, "Bus routes"])) == 184


def test_a_series_of_editions_can_repeat_its_description():
    rows = []
    for number in range(3):
        row = _record(number, f"river-{number}")
        row.update(title=f"River salinity {2020 + number}", notes="")
        row["resources"][0]["description"] = "Daily estuary salinity"
        rows.append(row)
    built = SealedCatalogFixture(rows)
    try:
        display = catalog_display_metadata(built.path, built.manifest_sha256)
        assert all(
            not row["repeated_descriptions"] for row in display.values()
        )
    finally:
        built.close()

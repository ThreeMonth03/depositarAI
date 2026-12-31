import pytest

from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.publishers import publisher_key


def _catalog(*publishers: tuple[str, str, str], **metadata):
    records = {}
    docs = []
    for index, (owner, title, slug) in enumerate(publishers):
        key = str(index)
        records[key] = {
            "publisher": (title,),
            "title": "Water samples",
            **metadata,
        }
        docs.append(
            {
                "dataset_id": key,
                "organization_id": owner,
                "organization_name": slug,
            }
        )
    return CatalogBundle("a", "b", tuple(docs), {}, records)


@pytest.mark.parametrize(
    ("title", "spelling"),
    [
        ("Ocean Data Center (ODC)", "odc"),
        ("Ocean Data Center (ODC)", "ocean data center"),
        ("海洋資料中心 Ocean Data Center", "海洋資料中心"),
        ("海洋資料中心 Ocean Data Center", "ocean data center"),
        ("海洋資料中心 (Ocean Data Center)", "ocean data center"),
        ("國立臺灣大學 (台大)", "台大"),
        ("Ocean Data Center (ODC)", "blue-archive"),
        ("Oceanographic Data Center (OGDC)", "ogdc"),
    ],
)
def test_only_attested_names_point_to_the_exact_title(title, spelling):
    record = ("one", title, "blue-archive")
    bundle = _catalog(record, record)
    assert bundle.publishers.by_name[spelling] == (title,)
    assert bundle.publishers.by_name is bundle.publishers.by_name


@pytest.mark.parametrize(
    ("title", "spelling"),
    [
        ("Ocean Data Center", "odc"),
        ("Ocean Data Center (XYZ)", "xyz"),
        ("Ocean Data Center (DCX)", "dcx"),
        ("Ocean Data Center (EOC)", "eoc"),
        ("Ocean Data Center (inland)", "inland"),
    ],
)
def test_no_guessed_initials_or_unsupported_short_names(title, spelling):
    bundle = _catalog(("one", title, "blue-archive"))
    assert not bundle.publishers.by_name.get(spelling)


@pytest.mark.parametrize(
    "spelling",
    [
        "water",
        "Taipei",
        "Taipei City",
        "臺灣",
        "南部",
        "Excel",
        "台南",
        "csv",
        "cc-by",
        "CC BY",
        "2024",
        "114年",
        "the",
        "example.org",
    ],
)
def test_conflicting_slug_is_unusable(spelling):
    bundle = _catalog(("one", "Ocean Data Center", spelling))
    assert not bundle.publishers.by_name.get(publisher_key(spelling))


def test_shared_spelling_and_shared_title_block_both_directions():
    bundle = _catalog(
        ("one", "Ocean Data Center (ODC)", "blue"),
        ("two", "Open Data Center (ODC)", "green"),
        ("three", "青山研究所", "green-1"),
        ("four", "青山研究所", "green-2"),
        ("", "山地研究所", "mountain"),
    )
    for spelling in ("odc", "青山研究所", "green-1", "green-2", "山地研究所"):
        assert not bundle.publishers.by_name.get(spelling)
    assert bundle.publishers.by_name["blue"] == ("Ocean Data Center (ODC)",)


def test_slug_of_organization_without_a_title_still_blocks_a_collision():
    bundle = _catalog(("one", "Blue Lab", "blue"), ("two", "", "blue"))
    assert not bundle.publishers.by_name["blue"]
    assert bundle.publishers.by_name["blue lab"] == ("Blue Lab",)
    assert bundle.publishers.collisions == 1


@pytest.mark.parametrize(
    "label", ["臺南市政府", "農業部", "Academia Sinica", "中央研究院"]
)
def test_full_title_survives_its_own_topics(label):
    bundle = _catalog(
        ("one", label, "archive"),
        title=f"{label} 110年水質監測",
        keywords=[label],
    )
    assert bundle.publishers.by_name[publisher_key(label)] == (label,)


def test_a_title_can_be_what_other_publishers_write_about():
    organizations = {
        "one": "Water Quality",
        "two": "水質",
        "three": "Bay Lab",
        "four": "Reef Lab",
        "five": "Dune Lab",
        "six": "Lake Lab",
    }
    subjects = {
        "one": ("Water Quality of 2020", ["water quality"]),
        "two": ("水質", []),
        "three": ("Tides by Bay Lab", ["tides"]),
    }

    def titles(*writers):
        records = {
            str(index): {
                "publisher": (
                    (organizations[owner],) if owner in organizations else ()
                ),
                "title": title,
                "keywords": keywords,
            }
            for index, (owner, (title, keywords)) in enumerate(writers)
        }
        documents = tuple(
            {"dataset_id": str(index), "organization_id": owner}
            for index, (owner, _) in enumerate(writers)
        )
        return CatalogBundle("a", "b", documents, {}, records).publishers

    # A dataset of its own says nothing about the other ones.
    own = titles(*subjects.items())
    assert not own.subjects
    # Neither do two other publishers, however many datasets they have. A
    # dataset without a publisher is not a third one.
    two = titles(
        *subjects.items(),
        *[("three", subjects["one"])] * 5,
        ("four", subjects["one"]),
        ("nobody", subjects["one"]),
    )
    assert not two.subjects
    others = titles(
        *subjects.items(),
        *((owner, subjects["one"]) for owner in ("four", "five", "six")),
        *((owner, ("水質監測", [])) for owner in ("one", "four", "five")),
    )
    assert others.subjects == {"Water Quality", "水質"}
    for name in ("water quality", "水質", "bay lab"):
        assert others.by_name[name] == own.by_name[name]


@pytest.mark.parametrize(
    "alias",
    ["Water", "水質", "English", "中文", "CSV", "試算表", "Rain", "雨量"],
)
def test_derived_names_reserve_both_scripts(alias):
    bundle = _catalog(
        ("one", f"觀測站 ({alias})", alias),
        title="臺北市水質監測 Water Quality Data",
        keywords=["Rain", "雨量"],
    )
    assert not bundle.publishers.by_name[publisher_key(alias)]

"""Find a dataset by the coordinates in its files."""

import json

import pytest

from depositarai.api.retrieval import index
from depositarai.api.retrieval.results import catalog_card
from depositarai.catalog import coordinates, policy, spatial, steps
from depositarai.catalog.build import identity
from depositarai.catalog.build.builder import build_bundle
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.errors import BundleError
from depositarai.operations.catalog import writer
from scripts.ci.source.catalog_recipe_sample import _dataset, _profile
from tests.support.sealed_catalog_fixture import evaluate

TAIPEI = (121.54504, 25.03712)
KAOHSIUNG = (120.29971, 22.59855)
KINMEN = (118.31453, 24.44519)
MARK = "工程座標 TWD97 "
PDF = ("PDF", "pdf", "application/pdf")
SHAPE = {"type": "Point", "coordinates": [121.3, 24.57]}


@pytest.mark.parametrize(
    ("east", "north", "zone", "point"),
    [
        # From the formula in Snyder, Map Projections: A Working Manual.
        (305000, 2770000, 0, TAIPEI),
        (178000, 2500000, 0, KAOHSIUNG),
        (180500, 2704500, 1, KINMEN),
        (308500, 2606000, 1, (119.57303, 23.55627)),
        (346000, 2894000, 1, (119.9602, 26.15435)),
    ],
)
def test_the_conversion_agrees_with_another_formula(east, north, zone, point):
    [meanings] = coordinates.points(f"{MARK}{east} {north}")
    assert meanings[zone] == pytest.approx(point, abs=1.1e-5)


@pytest.mark.parametrize(
    "text",
    [
        "座標 X:305000 Y:2770000",
        "TWD97 (305000.0,2770000.00)",
        "TM2 E=305000m N=2770000m",
    ],
)
def test_metres(text):
    [(point, _)] = coordinates.points(text)
    assert point == pytest.approx(TAIPEI, abs=1.1e-5)


@pytest.mark.parametrize(
    "text",
    [
        "位置：22.59855, 120.29971",
        "東經 120.29971 北緯 22.59855",
        "22°35'54.78\"N 120°17'58.96\"E",
        "北緯22度35分54.78秒、東經120度17分58.96秒",
        "22°35’54.78”N，120°17’58.96”E",
        "22° 35.913'N; 120° 17.983'E",
    ],
)
def test_degrees(text):
    [(point,)] = coordinates.points(text)
    assert point == pytest.approx(KAOHSIUNG, abs=1.1e-5)


@pytest.mark.parametrize(
    ("text", "place"),
    [
        ("座標 上游樣站-305000、2770000", TAIPEI),
        ("座標 305000-2770000", TAIPEI),
        ("中正橋-22.59855, 120.29971", KAOHSIUNG),
    ],
)
def test_a_hyphen_that_joins(text, place):
    [(point, *_)] = coordinates.points(text)
    assert point == place


def test_a_table():
    text = "X Y 座標 305000 2770000 178000 2500000"
    found = [meanings[0] for meanings in coordinates.points(text)]
    assert found == [TAIPEI, KAOHSIUNG]
    text = "121.500 25.100 120.300 22.600 "
    found = [meanings[0] for meanings in coordinates.points(text)]
    assert found == [(121.5, 25.1), (120.3, 22.6)]


@pytest.mark.parametrize(
    "text",
    [
        "工程經費 305000 元，總計 2770000 元",
        "座標 1305000 2770000",
        "座標 305000 27700001",
        "水溫 22.598 度，深度 120.3 公尺",
        "22°35'054\"N 120°17'58\"E",
        "39.90421, 116.40739",
        "-121.54504 25.03712",
        "座標 121.54504 -25.03712",
        "座標：−121.54504 25.03712",
        "座標 -305000 2770000",
        "座標 305000 -2770000",
        "座標 X:305000 Y:-2770000",
        "120.29971 120.30011",
    ],
)
def test_other_numbers(text):
    assert not list(coordinates.points(text))


@pytest.fixture
def build(tmp_path):
    """Build a catalog of datasets with one PDF file each, and read it."""

    def make(*entries, version=identity.RECIPE_VERSION):
        rows, texts = [], {}
        for number, (text, record) in enumerate(entries, 1):
            row = _dataset(number, PDF, notes="", **record)
            rows.append(row)
            texts[row["id"]] = [_profile(row, "PDF", text)]
        root = tmp_path / str(len(list(tmp_path.iterdir())))
        root.mkdir()
        source = root / "source.jsonl"
        source.write_text("".join(json.dumps(row) + "\n" for row in rows))
        output = root / "bundles"
        output.mkdir(mode=0o700)
        built = build_bundle(source, output, resource_context=texts)
        return built, CatalogBundle.load(
            built["bundle_path"],
            expected_manifest_sha256=built["manifest_sha256"],
            retain_display=True,
        )

    return make


def _extents(bundle):
    return [row["extent"] for row in bundle.condition_metadata.values()]


@pytest.mark.parametrize(
    "text",
    [
        MARK + "X:178000 Y:2500000",
        "位置：22.59855, 120.29971",
        "22°35'54.78\"N 120°17'58.96\"E",
    ],
    ids=["metres", "degrees", "minutes and seconds"],
)
def test_a_search_near_a_place_and_on_the_map_finds_it(build, text):
    _, bundle = build((text, {"title": "護岸工程"}))
    [document] = bundle.documents
    stored = writer.source_fields(bundle, document, "0" * 64)
    assert stored[spatial.PROVENANCE] == "file_coordinates"
    assert stored[spatial.TOWNSHIPS] == ["64000090"]
    assert stored[spatial.FIELD]["type"] == "Point"
    for key, found in (
        ("radius:120.3000000,22.6000000,1.000000", True),
        ("radius:120.3000000,22.6500000,1.000000", False),
        ("bbox:120.2500000,22.5500000,120.3500000,22.6500000", True),
        ("bbox:120.4500000,22.5500000,120.5500000,22.6500000", False),
        ("near:64000090", True),
        ("near:67000010", False),
        ("county:64000", True),
        ("county:67000", False),
    ):
        assert evaluate(index.area_filter(key), stored) is found, key
    card = catalog_card(
        document, bundle.condition_metadata[document["dataset_id"]], 1
    )
    assert card["coverage_counties"] == ["64000"]
    label, _ = spatial.area_definition("near:64000090")
    assert label.startswith("高雄市前鎮區附近")
    assert card["coverage_source"] == "files"


def test_a_named_district_cannot_locate_a_station_in_two_boxes(build):
    title = "臺北市信義區水質監測"
    _, bundle = build(
        ("水質", {"title": title}),
        ("位置：25.0335, 121.5645", {"title": title}),
    )
    named, point = _extents(bundle)
    assert named == {"provenance": "inferred_region", "codes": ("63000020",)}
    assert point["provenance"] == "file_coordinates"
    rows = [
        writer.source_fields(bundle, doc, "0" * 64) for doc in bundle.documents
    ]
    for key, expected in (
        ("bbox:121.5640000,25.0330000,121.5650000,25.0340000", [False, True]),
        ("bbox:121.5750000,25.0280000,121.5760000,25.0290000", [False, False]),
        ("radius:121.5645000,25.0335000,0.100000", [False, True]),
        ("radius:121.5645000,25.0335000,5.000000", [True, True]),
        ("bbox:121.5500000,25.0000000,121.6000000,25.0500000", [True, True]),
        ("county:63000020", [True, True]),
    ):
        clause = index.area_filter(key)
        assert [evaluate(clause, row) for row in rows] == expected, key


def test_what_the_publisher_gives_wins(build):
    box = {"x_min": 121.4, "y_min": 25.0, "x_max": 121.5, "y_max": 25.1}
    text = MARK + "178000 2500000"
    _, bundle = build(
        (text, {"spatial": SHAPE}),
        (text, box),
        (text, {"spatial": {"type": "Polygon", "coordinates": []}}),
    )
    assert [extent["provenance"] for extent in _extents(bundle)] == [
        "geometry",
        "bbox_derived",
        "unknown",
    ]


def test_a_named_town_stays_beside_the_points(build):
    # Two bridges in two towns, and the title names one of them.
    text = "22.59855, 120.29971 22.68000, 120.30000"
    built, bundle = build((text, {"title": "高雄市左營區護岸工程"}))
    [extent] = _extents(bundle)
    assert extent["provenance"] == "file_coordinates"
    assert extent["shape"]["coordinates"] == (KAOHSIUNG, (120.3, 22.68))
    names = [spatial.area_name(code) for code in extent["codes"]]
    assert sorted(names) == ["高雄市前鎮區", "高雄市左營區"]
    counters = built["manifest"]["normalization_counters"]
    assert counters["extent_file_coordinates"] == 1


OTHER_TOWN = (MARK + "178000 2500000", {"title": "高雄市左營區護岸工程"})


def test_only_the_county_is_known_if_text_and_file_name_other_towns(build):
    built, bundle = build(OTHER_TOWN)
    [document] = bundle.documents
    key = document["dataset_id"]
    metadata = bundle.condition_metadata[key]
    assert metadata["extent"] == spatial.UNKNOWN
    stored = writer.source_fields(bundle, document, "0" * 64)
    for place, state in (
        ("near:64000030", "unknown"),
        ("near:64000090", "unknown"),
        ("near:63000020", "unknown"),
        ("bbox:120.2500000,22.5500000,120.3500000,22.6500000", "unknown"),
        ("county:64000", "match"),
        ("county:63000", "outside"),
    ):
        inside = evaluate(index.area_filter(place), stored)
        assert inside is (state == "match"), place
        hits = frozenset({key} if inside else ())
        assert index.place_state(key, metadata, hits, place) == state, place
    counters = built["manifest"]["normalization_counters"]
    assert counters["refused_extent_other_town"] == 1


def test_an_older_catalog_has_both_towns(build, monkeypatch):
    monkeypatch.setattr(identity, "RECIPE_VERSION", 6)
    _, bundle = build(OTHER_TOWN)
    [extent] = _extents(bundle)
    assert extent["provenance"] == "file_coordinates"
    assert {"64000030", "64000090"} == set(extent["codes"])


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        (MARK + "305000 2770000", "elsewhere"),
        ("TWD67 座標 178000 2500000", "old_system"),
        (
            " ".join(f"{22.6 + n / 1000:.5f} 120.30000" for n in range(21)),
            "too_many",
        ),
    ],
)
def test_a_dataset_keeps_its_town_if_the_points_are_in_doubt(
    build, text, reason
):
    built, bundle = build((text, {"title": "高雄市左營區護岸工程"}))
    [extent] = _extents(bundle)
    assert extent == {"provenance": "inferred_region", "codes": ("64000030",)}
    counters = built["manifest"]["normalization_counters"]
    assert counters[f"refused_extent_{reason}"] == 1


def test_only_the_points_in_the_named_county_count(build):
    text = MARK + "178000 2500000 305000 2770000"
    built, bundle = build((text, {"title": "高雄市前鎮區護岸工程"}))
    [extent] = _extents(bundle)
    assert extent["shape"] == {"type": "Point", "coordinates": KAOHSIUNG}
    counters = built["manifest"]["normalization_counters"]
    assert counters["refused_extent_elsewhere"] == 1


def test_twenty_points_and_no_box_around_them(build):
    text = " ".join(f"{22.6 + n / 1000:.5f} 120.30000" for n in range(20))
    _, bundle = build((text, {"title": "護岸工程"}))
    [extent] = _extents(bundle)
    assert extent["shape"]["type"] == "MultiPoint"
    assert len(extent["shape"]["coordinates"]) == 20


def test_two_numbers_that_fit_both_zones(build):
    # On land in Penghu with one zone, and in Hualien with the other.
    text = MARK + "302000 2611000"
    _, bundle = build(
        (text, {"title": "護岸工程"}),
        (text, {"title": "澎湖縣西嶼鄉護岸工程"}),
        (text, {"title": "花蓮縣豐濱鄉護岸工程"}),
    )
    unclear, penghu, hualien = _extents(bundle)
    assert unclear["provenance"] == "unknown"
    assert penghu["codes"] == ("10016040",)
    assert hualien["codes"] == ("10015080",)


def _steps_until(version):
    return tuple(step for step in steps.STEPS if step.since <= version)


def test_the_check_reads_the_files_again(build, monkeypatch):
    own = steps.STEPS
    others = [step for step in own if step.field != "extent"]
    monkeypatch.setattr(steps, "STEPS", others)
    built, _ = build((MARK + "178000 2500000", {"title": "護岸工程"}))
    monkeypatch.setattr(steps, "STEPS", own)
    with pytest.raises(BundleError, match="extent disagrees with source"):
        CatalogBundle.load(
            built["bundle_path"],
            expected_manifest_sha256=built["manifest_sha256"],
        )


def test_recipe_five_survives_repeated_descriptions(build, monkeypatch):
    publisher = {"id": "sample-lab", "name": "lab", "title": "Lab"}
    records = [
        ("Report", {"title": title, "organization": publisher})
        for title in ("Birds", "Rivers", "Forests")
    ]
    with monkeypatch.context() as older:
        older.setattr(identity, "RECIPE_VERSION", 5)
        built, _ = build(*records)
    old = CatalogBundle.load(
        built["bundle_path"],
        expected_manifest_sha256=built["manifest_sha256"],
        retain_display=True,
    )
    assert old.recipe_version == 5
    assert len(old.display) == 3
    assert all(
        not row["repeated_descriptions"] for row in old.display.values()
    )
    _, current = build(*records)
    assert current.recipe_version == identity.RECIPE_VERSION
    assert not policy.needs_newer_program(current.recipe_version)
    assert policy.needs_newer_program(current.recipe_version + 1)
    assert all(
        row["repeated_descriptions"] == (0,)
        for row in current.display.values()
    )


def test_a_catalog_from_before_can_still_be_read(build, monkeypatch):
    before = policy.recipe_source_identity(2)
    with monkeypatch.context() as older:
        older.setattr(steps, "STEPS", _steps_until(2))
        older.setattr(policy, "recipe_source_identity", lambda _: before)
        built, _ = build((MARK + "178000 2500000", {"title": "護岸工程"}))
    bundle = CatalogBundle.load(
        built["bundle_path"],
        expected_manifest_sha256=built["manifest_sha256"],
    )
    assert bundle.recipe_version == 2
    assert _extents(bundle) == [spatial.UNKNOWN]


@pytest.mark.parametrize(
    "text",
    [
        "座標" + "305000 2770000 " * 600,
        "座標" + "100000 2999999 " * 600,
        "座標" + "305000" * 1400,
        "120°" * 2100,
        "120°59'" * 1200,
    ],
    ids=["one place", "in the sea", "no gaps", "degrees", "minutes"],
)
def test_a_hostile_text_takes_little_work(monkeypatch, text):
    asked = []
    towns = spatial.point_townships
    monkeypatch.setattr(
        spatial,
        "point_townships",
        lambda *args: asked.append(1) or towns(*args),
    )
    empty = {"extent": spatial.UNKNOWN, "spatial_issues": []}
    files = (text[:8192],) * 3
    steps.Coordinates().find(steps.Record(empty, files=files))
    # Each pair of numbers has two meanings, and needs 15 characters.
    assert len(asked) <= 3 * 2 * 8192 / 15

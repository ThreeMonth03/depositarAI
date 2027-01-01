"""Add a made-up step, as somebody would who needs one more field."""

import gzip
import json
import re

import pytest

from depositarai.catalog import policy, spatial, steps
from depositarai.catalog.build import identity
from depositarai.catalog.build.identity import RECIPE_VERSION
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.errors import BundleError
from depositarai.operations.metadata_sync.comparison import compare
from tests.support.projection import make_bundle

MAP = {"title": "Topographic map 1:25000"}
ROWS = {1: MAP, 2: {**MAP, "keywords": ["1:5000"]}}


class Scale(steps.Step):
    """The scale of a map, such as 1:25000."""

    field = "inferred_scale"
    since = RECIPE_VERSION

    def given(self, catalog):
        return any(name.startswith("1:") for name in catalog["keywords"])

    def find(self, record):
        found = re.search(r"1:(\d+)", record.catalog["title"])
        return found and {"source": "title", "scale": int(found[1])}


class OtherScale(Scale):
    def find(self, record):
        return super().find(record) and {"source": "title", "scale": 1}


class NewScale(Scale):
    since = RECIPE_VERSION + 1


@pytest.fixture
def build(tmp_path, monkeypatch):
    """Build a small catalog, with one more step or without it."""
    own = steps.STEPS

    def make(name, *more):
        root = tmp_path / name
        root.mkdir()
        monkeypatch.setattr(steps, "STEPS", (*own, *more))
        return make_bundle(root, 3, overrides=ROWS)

    return make


@pytest.fixture
def build_records(tmp_path):
    return lambda rows: make_bundle(tmp_path, len(rows), overrides=rows)


@pytest.mark.parametrize(("version", "town"), [(6, "北投區"), (7, "龍崎區")])
def test_each_catalog_keeps_the_place_rules_of_its_version(
    build_records, monkeypatch, version, town
):
    monkeypatch.setattr(identity, "RECIPE_VERSION", version)
    row = {"title": "夢幻湖調查", "notes": "採樣地點：龍崎區。"}
    built = build_records({1: row})
    [metadata] = built.condition_metadata.values()
    [code] = metadata["extent"]["codes"]
    assert spatial.area_name(code).endswith(town)


def test_a_new_step_is_built_and_ready_for_the_search(build, tmp_path):
    built = build("new", Scale())
    value = {"source": "title", "scale": 25000}
    first, given, without = built.condition_metadata.values()
    assert first["inferred_scale"] == value
    assert "inferred_scale" not in given
    assert "inferred_scale" not in without
    [corpus] = tmp_path.glob("new/bundles/sha256-*/corpus.v2.jsonl.gz")
    saved = json.loads(gzip.decompress(corpus.read_bytes()).splitlines()[0])
    assert saved["inferred_scale"] == value


@pytest.mark.parametrize(
    ("built_with", "checked_with", "error"),
    [
        (Scale(), OtherScale(), "inferred scale disagrees with source"),
        (None, Scale(), "inferred scale disagrees with source"),
        (Scale(), None, "corpus record is invalid"),
    ],
    ids=["another value", "no value", "an unknown field"],
)
def test_the_check_runs_the_new_step_again(
    build, tmp_path, monkeypatch, built_with, checked_with, error
):
    own = steps.STEPS
    built = build("new", *filter(None, [built_with]))
    monkeypatch.setattr(steps, "STEPS", (*own, *filter(None, [checked_with])))
    [folder] = tmp_path.glob("new/bundles/sha256-*")
    with pytest.raises(BundleError, match=error):
        CatalogBundle.load(
            folder, expected_manifest_sha256=built.manifest_sha256
        )


def test_a_catalog_from_before_the_step_can_still_be_read(
    build, tmp_path, monkeypatch
):
    own = steps.STEPS
    built = build("old")
    monkeypatch.setattr(steps, "STEPS", (*own, NewScale()))
    [folder] = tmp_path.glob("old/bundles/sha256-*")
    again = CatalogBundle.load(
        folder, expected_manifest_sha256=built.manifest_sha256
    )
    assert again.condition_metadata == built.condition_metadata


class Period(Scale):
    field = "derived_coverage"


def test_a_catalog_with_the_field_of_a_former_step_can_still_be_read(
    build, tmp_path, monkeypatch
):
    own = steps.STEPS
    built = build("old", Period())
    monkeypatch.setattr(steps, "STEPS", own)
    [folder] = tmp_path.glob("old/bundles/sha256-*")
    again = CatalogBundle.load(
        folder, expected_manifest_sha256=built.manifest_sha256
    )
    [first, *_] = again.condition_metadata.values()
    assert "derived_coverage" not in first


LINKED = {"url": "https://depositarai.test/files/data.csv"}
CLOSED = {"description": "未公開，意者請洽惡地協作"}


@pytest.mark.parametrize(
    ("files", "access"),
    [
        ([LINKED], "available"),
        ([{"original_url": LINKED["url"]}], "available"),
        ([{"url": "https://", "ckan_url": LINKED["url"]}], "available"),
        ([{"cache_url": LINKED["url"]}], "available"),
        ([{"url": "https://example.org/Old Map 1783.jpg"}], "available"),
        ([{"url": "a.csv"}], "none"),
        ([{"url": "https://"}], "none"),
        ([{"url": "https://www.youtube.com/watch?v=clip"}], "none"),
        ([{"original_url": "https://user@example.org/file"}], "none"),
        ([{"url": "https://bad host/file"}], "none"),
        ([{"description": "未公開資料的研究方法"}], "none"),
        ([{"description": "未公開，僅供內部使用"}], "none"),
        ([CLOSED, LINKED], "available"),
        ([CLOSED], "on_request"),
        ([CLOSED, CLOSED], "on_request"),
        # The record says it only of one file.
        ([CLOSED, {"description": "調查報告"}], "none"),
        ([{"description": "整理未公開的日記"}], "none"),
        ([{"url": " "}], "none"),
        ([], "none"),
        (None, "none"),
    ],
)
def test_a_record_says_how_to_get_its_files(build_records, files, access):
    built = build_records({1: {"resources": files, "notes": "未公開"}})
    [found] = built.condition_metadata.values()
    assert found["inferred_file_access"] == access
    # No CKAN field has it, so the condition takes it from the step.
    assert "file_access" not in found
    assert built.condition_values["file_access"] == {access}


def test_each_step_belongs_to_a_version_that_exists():
    assert all(1 <= step.since <= RECIPE_VERSION for step in steps.STEPS)


def test_the_search_api_knows_the_newest_recipe():
    assert policy.NEWEST_RECIPE == RECIPE_VERSION


def test_the_comparison_of_two_catalogs_names_the_new_field(build):
    [changed] = compare(build("old", Scale()), build("new", OtherScale()))[
        "changed"
    ]
    assert changed["fields"] == ["inferred_scale"]

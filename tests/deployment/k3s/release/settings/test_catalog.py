"""A release keeps to the source, the model and the words of its catalog."""

import json
import shutil
from pathlib import Path

import pytest

from depositarai.catalog import embedding
from depositarai.operations.deployment.release import settings
from scripts.ci.source.catalog_recipe_output import build_sample
from tests.support.private_files import private_text


def test_catalog_normalization_preserves_path_case_and_rejects_bad_paths(
    tmp_path,
):
    given = tmp_path / "site.yaml"
    given.write_text(
        'site: {address: "https://CKAN.Example.ORG/Data/", '
        "name: {zh: 館藏, en: Library}}\n"
        "storage: {folder: /site/}\n"
        "sharedSearches: {hostPath: /shared/, directory: /records/}\n"
    )
    values = settings.site_overrides("site", ["-f", given], install=True)
    assert values["site"]["address"] == "https://ckan.example.org/Data"
    assert values["storage"]["folder"] == "/site"
    assert values["sharedSearches"]["hostPath"] == "/shared"
    assert values["sharedSearches"]["directory"] == "/records"
    original = given.read_text()
    for path in ("//", "/../", "/./", "?query", "/%2f/"):
        given.write_text(original.replace("Data/", "Data" + path))
        with pytest.raises(ValueError, match="address"):
            settings.site_overrides("site", ["-f", given], install=True)


def test_release_cannot_change_the_catalog_source(folder):
    installed = folder / "values.json"
    installed.write_text('{"sourceRevision":"a","site":null}')
    values = folder / "site.yaml"
    values.write_text(
        "site: {address: https://example.org, name: {zh: 館藏, en: Library}, "
        "filter: '', fields: {}, types: []}"
    )
    with pytest.raises(ValueError, match="make-the-catalog-anew"):
        settings.main("site", folder, "-f", installed, "-f", values)
    assert not (folder / "settings.json").exists()


@pytest.mark.parametrize("slot", [None, "first", "a" * 16])
def test_embedding_change_stops_before_settings_are_stored(
    site, folder, capsys, slot
):
    (folder / "catalog").mkdir()
    built = build_sample(folder / "catalog")
    identity = {
        "bundle": built["bundle_id"],
        "manifest": built["manifest_sha256"],
        "embeddingManifest": embedding.R07_MODEL_DIGEST,
    }
    storage = {
        "folder": str(folder),
        "bundle": str(
            Path(built["bundle_path"]).relative_to(folder / "catalog")
        ),
    }
    files = ()
    if slot:
        active = {
            "slot": slot,
            "bundle_id": built["bundle_id"],
            "manifest": built["manifest_sha256"],
            "bundle_path": built["bundle_path"],
        }
        private_text(folder / "refresh.json", json.dumps({"active": active}))
        files = ("--refresh-root", str(folder))
    if slot and slot != "first":
        # The chart still names the seed. Only the promoted catalog is mounted.
        identity.update(bundle="b" * 64, manifest="c" * 64)
        storage = {}
    with pytest.raises(
        ValueError, match="catalog_embedding_mismatch.*make-the-catalog-anew"
    ):
        site[0](
            capsys,
            files=files,
            identity=identity,
            storage=storage,
            refresh={"slot": slot},
        )
    assert site[1] == []
    assert not (folder / "objects.json").exists()


def test_a_release_takes_r07_only_with_an_index_of_r07(
    site, folder, capsys, monkeypatch
):
    (folder / "catalog").mkdir()
    words = settings.CHART.parents[1] / "config/opensearch/dictionary"
    shutil.copytree(words, folder / "dictionary")
    base, r07 = embedding.MODEL_DIGEST, embedding.R07_MODEL_DIGEST
    with monkeypatch.context() as default:
        default.setattr(embedding, "MODEL_DIGEST", r07)
        built = build_sample(folder / "catalog")
    path = Path(built["bundle_path"]).relative_to(folder / "catalog")

    def release(digest):
        identity = {
            "bundle": built["bundle_id"],
            "manifest": built["manifest_sha256"],
            "embeddingManifest": digest,
        }
        storage = {"folder": str(folder), "bundle": str(path)}
        site[0](capsys, identity=identity, storage=storage)

    with pytest.raises(ValueError, match="another model.*embeddingManifest"):
        release(base)
    assert not (folder / "settings.json").exists()
    release(r07)
    assert (folder / "settings.json").exists()


def test_dictionary_mismatch(folder):
    data = folder / "dictionary"
    shutil.copytree(
        settings.CHART.parents[1] / "config/opensearch/dictionary", data
    )
    (data / "en/stopwords.txt").write_text("old")
    with pytest.raises(ValueError, match="dictionary"):
        settings.main(
            "--pull-only", "site", folder, "--set", f"storage.folder={folder}"
        )


def test_dictionary_on_a_separate_volume(folder, monkeypatch):
    words = folder / "words"
    shutil.copytree(
        settings.CHART.parents[1] / "config/opensearch/dictionary", words
    )
    objects = {
        "pvc": {"spec": {"volumeName": "words"}},
        "pv": {
            "spec": {
                "local": {"path": str(words)},
                "claimRef": {"name": "terms", "namespace": "site"},
            }
        },
    }
    monkeypatch.setattr(
        settings,
        "get",
        lambda ns, kind, *args, **kw: json.dumps(objects[kind]).encode(),
    )
    options = [
        "--pull-only",
        "site",
        folder,
        "--set",
        "inputs.catalogDictionary=terms",
    ]
    settings.main(*options)
    (words / "en/stopwords.txt").write_text("old")
    with pytest.raises(ValueError, match="dictionary"):
        settings.main(*options)

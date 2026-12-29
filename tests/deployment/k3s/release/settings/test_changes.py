"""A release shows what it changes before it changes it."""

import json

import pytest

from depositarai.operations.deployment.release import settings
from depositarai.operations.deployment.release.commands import ReleaseError


def test_the_changes_are_shown_before_a_release(site, capsys):
    items, values, shown = site[0](capsys)
    assert "\n-old line\n" in shown
    assert "- web: web:old\n+ web: web:new\n" in shown
    assert "Settings that" in shown
    assert "- retired: old\n+ retired: none" in shown
    assert "frontMachineListener:" not in shown
    assert {item["kind"] for item in items.values()} == {"ConfigMap"}
    # Before a release, the same list appears, and the cluster stays as it is.
    assert site[0](capsys, "--pull-only") == (
        {},
        values,
        shown.removesuffix("applied\n"),
    )


@pytest.mark.parametrize("flags", [(), ("--pull-only",)])
def test_a_release_names_the_values_that_change(tmp_path, capsys, flags):
    revision = "a" * 40
    images = {"web": "web@old", "frontMachineListener": "edge@old"}
    installed = {
        "sourceRevision": revision,
        "images": images,
        "models": {"reranker": {"enabled": True}, "answer": {"model": "m"}},
        "operator": {"name": "Library", "email": "old@example.org"},
        "refresh": {"slot": "first"},
        # Another spelling of the same site changes nothing.
        "site": None,
        "monitoring": True,
        "requests": {"web": {"cpu": "1"}},
    }
    stored = tmp_path / "values.json"
    stored.write_text(json.dumps(installed))
    (tmp_path / "installed.json").write_text(json.dumps(installed))
    (tmp_path / "images.json").write_text('{"images": {"web": "web@new"}}')
    given = tmp_path / "site.yaml"
    options = ["site", tmp_path, "--set-string", f"sourceRevision={'b' * 40}"]
    options += ["-f", stored, "-f", given, "-f", tmp_path / "images.json"]

    def names():
        settings.main(*flags, *options)
        shown = capsys.readouterr().out
        assert "example.org" not in shown and "private" not in shown
        return shown.split("Values that change (names only):\n")[1].split()

    given.write_text("monitoringKeepsLogs: true\npage: {}\n")
    assert names() == ["none"]
    given.write_text(
        "models: {reranker: {enabled: false}, answer: null}\n"
        "operator: {email: new@example.org}\n"
        "images: {frontMachineListener: edge@new}\n"
        "inputs: {catalogDownload: private-claim}\n"
        "requests: {web: null}\n"
    )
    assert names() == [
        "images.frontMachineListener",
        "inputs.catalogDownload",
        "models.answer",
        "models.answer.model",
        "models.reranker.enabled",
        "operator.email",
        "requests.web",
        "requests.web.cpu",
    ]
    settings.show_values({"a": 1, "b": [0]}, {"a": True, "b": [False]})
    assert capsys.readouterr().out.split()[-2:] == ["a", "b"]


def test_only_install_changes_the_start(tmp_path, monkeypatch):
    stored, given = tmp_path / "values.json", tmp_path / "site.yaml"

    def release(installed, start):
        stored.write_text(json.dumps(installed))
        given.write_text(f"refresh: {{enabled: true, start: '{start}'}}")
        settings._release_values("site", tmp_path, ["-f", stored, "-f", given])

    older = {"sourceRevision": "a" * 40}
    seven = {**older, "refresh": {"enabled": True, "start": "07:30"}}
    # An older version also took an empty refresh.
    for installed in ({}, older, {**older, "refresh": None}):
        release(installed, "19:30")
        with pytest.raises(ReleaseError, match="^Only install changes"):
            release(installed, "07:30")
    release(seven, "07:30")
    with pytest.raises(ReleaseError, match="^Only install changes"):
        release(seven, "19:30")
    monkeypatch.setenv("SITE_FOLDER_LOCK_FD", "4")
    release({}, "07:30")

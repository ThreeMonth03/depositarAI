"""A setting with its old name still works, until its date."""

import json

import pytest

from depositarai.operations.deployment.release import settings
from depositarai.operations.deployment.release.slot import stored_slot
from tests.deployment.k3s.chart.test_my_site import render


@pytest.mark.parametrize(
    "name", ["refresh.capacityReader", "eligibility.writer", "notice.writer"]
)
def test_an_old_name_of_the_refresh_user_stops_the_release(
    site, folder, capsys, name
):
    part, field = name.split(".")
    installed = {"images": {}, part: {field: "fixture"}}
    (folder / "installed.json").write_text(json.dumps(installed))
    with pytest.raises(ValueError, match=f"^refresh.user must .* {name}$"):
        site[0](capsys)
    assert not (folder / "settings.json").exists()
    assert site[0](capsys, refresh={"user": "fixture"})[1]


@pytest.mark.parametrize("preview", [False, True])
def test_release_names_only_retired_site_settings(tmp_path, capsys, preview):
    given = tmp_path / "site.yaml"
    given.write_text(
        "cutover: {nodeName: sensitive, enabled: true}\n"
        "entryPolicy: {tightened_quotas: {session_limit: 7}}\n"
    )
    stored = tmp_path / "values.json"
    stored.write_text('{"monitoring": false}')
    (tmp_path / "installed.json").write_text(stored.read_text())
    (tmp_path / "images.json").write_text("{}")
    options = ("-f", str(given))
    settings.main("--check-site", "site", *options)
    flag = ("--pull-only",) if preview else ()
    settings.main(*flag, "site", tmp_path, "-f", str(stored), *options)
    output = capsys.readouterr().out
    assert [line for line in output.splitlines() if "2027" in line] == [
        "cutover.nodeName: use placement.nodeName by 2027-03-31.",
        "cutover.enabled: remove by 2027-03-31.",
        "entryPolicy.tightened_quotas.session_limit: use "
        "entryPolicy.tightened_quotas.session_per_guest by 2027-03-31.",
    ]
    assert "sensitive" not in output
    assert "monitoring" not in output


def test_old_options_are_written_with_new_names(tmp_path):
    name = tmp_path / "name"
    name.write_text("fixture")
    old = tmp_path / "old.yaml"
    old.write_text("monitoring: false")
    options = (
        "-f",
        old,
        "--set-file",
        f"cutover.nodeName={name}",
        "--set",
        "entryPolicy.session_limit=7",
    )
    normalized = tmp_path / "normalized.json"
    settings._release_values("site", tmp_path, options)
    assert json.loads(normalized.read_bytes()) == {
        "monitoringKeepsLogs": False,
        "placement": {"nodeName": "fixture"},
        "entryPolicy": {"session_per_guest": 7},
    }
    assert render("-f", normalized) == render(
        "--set",
        "monitoringKeepsLogs=false,placement.nodeName=fixture,"
        "entryPolicy.session_per_guest=7",
    )


def test_old_overrides_win_over_installed_values(tmp_path):
    proxy = {"clientFingerprints": ["a", "b"], "settings": {"x": 1, "y": 2}}
    installed = {
        "cutover": {"office": proxy},
        "entryPolicy": {"session_limit": 5, "quota_global": 300},
        "monitoring": False,
    }
    stored = tmp_path / "values.json"
    stored.write_text(json.dumps(installed))
    given = tmp_path / "given.yaml"
    given.write_text("entryPolicy:\n  session_limit: 7\n")
    sets = (
        "monitoring=true",
        "cutover.office.settings.y=3",
        "entry.proxy.clientFingerprints[0]=c",
    )
    options = ("-f", stored, "-f", given, "--set", ",".join(sets))
    assert settings._release_values("site", tmp_path, options) == {
        "entry": {
            "proxy": {
                "clientFingerprints": ["c", "b"],
                "settings": {"x": 1, "y": 3},
            }
        },
        "entryPolicy": {"session_per_guest": 7, "quota_global": 300},
        "monitoringKeepsLogs": True,
    }


@pytest.mark.parametrize(
    ("installed", "sets"),
    [
        ({"monitoring": False, "monitoringKeepsLogs": True}, "a=1"),
        (
            {"monitoring": False},
            "monitoring=false,monitoringKeepsLogs=true",
        ),
    ],
)
def test_an_old_and_a_new_name_must_agree(tmp_path, installed, sets):
    stored = tmp_path / "values.json"
    stored.write_text(json.dumps(installed))
    options = ("-f", stored, "--set", sets)
    with pytest.raises(ValueError, match="monitoringKeepsLogs disagree"):
        settings._release_values("site", tmp_path, options)


def test_installed_values_move_before_new_overrides(tmp_path):
    previous = {
        "cutover": {
            "publicOrigin": "https://search.example.org",
            "nodeName": "fixture",
            "refreshSlot": "seed",
            "office": {"enabled": False, "settings": "old", "tls": "tls"},
            "gpuEnabled": True,
        },
        "monitoring": False,
        "sourceLogExpiryReady": True,
        "entryPolicy": {
            "session_limit": 7,
            "quota_individual_window_seconds": 7200,
            "tightened_quotas": {"session_limit": 4},
        },
        "placement": {"gpuNodeLabel": "gpu"},
        "refresh": {"user": "reader"},
    }
    installed = tmp_path / "installed.json"
    values = tmp_path / "values.json"
    for file in (installed, values):
        file.write_text(json.dumps(previous))
    options = (
        "-f",
        values,
        "--set",
        "entry.proxy.precheck=true,entryPolicy.session_per_guest=8",
        "--set-string",
        "refresh.slot=0123456789abcdef",
    )
    result = settings._release_values("site", tmp_path, options)
    expected = {
        "entry": {
            "origin": "https://search.example.org",
            "proxy": previous["cutover"]["office"] | {"precheck": True},
        },
        "placement": {"nodeName": "fixture", "gpuNodeLabel": "gpu"},
        "refresh": {"user": "reader", "slot": "0123456789abcdef"},
        "monitoringKeepsLogs": False,
        "logCleanupConfirmed": True,
        "entryPolicy": {
            "session_per_guest": 8,
            "quota_guest_window_seconds": 7200,
            "tightened_quotas": {"session_per_guest": 4},
        },
    }
    assert result == expected
    new = tmp_path / "new.json"
    new.write_text(json.dumps(expected))
    assert render("-f", tmp_path / "normalized.json") == render("-f", new)
    assert json.loads(installed.read_text()) == previous
    assert stored_slot(previous) == "seed"
    assert stored_slot(result) == "0123456789abcdef"

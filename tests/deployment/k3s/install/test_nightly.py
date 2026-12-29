"""The installation starts, stops and checks the timers of the refresh."""

import json
import os
import pwd
import re
import sys
from pathlib import Path

import pytest

from depositarai.conditions.found_facts import FOLDER
from depositarai.operations.deployment.install import (
    catalog,
    inputs,
    nightly,
    run,
)
from depositarai.operations.deployment.refresh.record import (
    SLOT,
    START,
    STATE,
)
from depositarai.operations.deployment.release import units
from depositarai.operations.metadata_sync import cache
from tests.support.handbook import commands_under

from .stand_in_machine import (
    DIGEST,
    FILES,
    OFF,
    REFRESH,
    REVISION,
    as_new,
    installed,
    invoke,
    refused,
)


def test_install_uses_first_only_for_a_new_site(machine, file):
    installed(file)
    assert machine.values["refresh"]["slot"] == "first"
    machine.values["refresh"] = {"slot": "seed"}
    machine.objects["service", run.API]["spec"]["selector"][SLOT] = "seed"
    installed(file)
    assert machine.values["refresh"]["slot"] == "seed"


@pytest.mark.parametrize("start", ["", "[1]", '"7:30"', '"07:00"', '"20:30"'])
def test_a_start_that_does_not_fit_stops_first(machine, refresh_config, start):
    text = refresh_config.read_text()
    refresh_config.write_text(
        text.replace(REFRESH, f"refresh: {{enabled: true, start: {start}}}")
    )
    assert refused(refresh_config, machine).startswith(
        "The installation stopped: refresh.start: expected a time in UTC "
        'at half past an hour, from "00:30" to "19:30".\n'
    )


def test_the_timers_follow_the_start_in_the_settings(
    machine, folder, refresh_config
):
    directory = units.user_unit_directory()
    config = folder / nightly.SETTINGS

    def written():
        return {file.name: file.read_text() for file in directory.iterdir()}

    text = refresh_config.read_text()
    installed(refresh_config)
    usual = written()
    assert "start" not in json.loads(config.read_bytes())
    # YAML 1.1 reads a time without quotes as a number. Helm doesn't.
    for given, start, switch, facts in (
        ('"00:30"', "00:30", "01:45", "01:55"),
        ("18:30", "18:30", "19:45", "19:55"),
    ):
        change = f"refresh: {{enabled: true, start: {given}}}"
        refresh_config.write_text(text.replace(REFRESH, change))
        status, out, err = invoke(refresh_config, "--check")
        assert (status, err) == (0, "")
        assert f"The catalog is updated every day at {start} UTC, " in out
        assert f"every day at {start} UTC." in installed(refresh_config)
        assert json.loads(config.read_bytes())["start"] == start
        moved = {"19:30": start, "20:45": switch, "20:55": facts}
        assert written() == {
            name: re.sub("|".join(moved), lambda old: moved[old[0]], unit)
            for name, unit in usual.items()
        }
    refresh_config.write_text(text)
    assert "every day at 19:30 UTC." in installed(refresh_config)
    assert "start" not in json.loads(config.read_bytes())
    assert written() == usual


def test_the_refresh_starts_with_the_first_installation(
    machine, folder, refresh_config
):
    out = installed(refresh_config)
    assert machine.timers
    assert machine.switched == {
        f"depositarai-k3s-{name}.timer": "enable"
        for name in ("refresh", "visibility", "find-facts")
    }
    assert out.endswith(
        commands_under("install.md", "Start the installation", "text")
    )
    # Until then, the site has only its first catalog.
    assert [scope[2] for scope, _, _ in machine.releases] == ["", ""]
    state = json.loads((folder / STATE).read_text())
    settings = json.loads((folder / nightly.SETTINGS).read_text())
    assert state["active"] == {**settings["seed"], "slot": "first"}
    assert state["service_uid"] == "service-1"
    assert state["catalog_switch"]["day"] is None
    assert settings["seed"]["revision"] == REVISION
    assert settings["seed"]["vectors_sha256"] == "3"
    # This volume of the chart is the folder `cache` in the root.
    assert settings["cache_claim"] in inputs.VOLUMES
    assert settings["root"] == str(folder)
    # Kubernetes finds this folder, so it doesn't make one as root.
    found = folder / "cache" / FOLDER
    assert found.stat().st_mode & 0o777 == 0o700
    # The hourly check writes its file before the first refresh.
    (folder / "cache/download").mkdir()
    with cache.locked_cache(folder / "cache"):
        pass


def test_a_later_run_leaves_the_catalog_to_the_refresh(
    machine, folder, refresh_config
):
    installed(refresh_config)
    state = json.loads((folder / STATE).read_text())
    state["active"]["slot"] = "0123456789abcdef"
    inputs.write(folder / STATE, json.dumps(state))
    service = machine.objects["service", "conversation-api"]
    service["spec"]["selector"][SLOT] = "0123456789abcdef"
    # Only the refresh needs this file now, and it has its own copy.
    (folder / catalog.RECORD).unlink()
    text = refresh_config.read_text().replace(
        REFRESH, f"{REFRESH[:-1]}, {FILES}}}"
    )
    refresh_config.write_text(text)
    machine.copy.reset_mock()
    machine.fill.reset_mock()
    installed(refresh_config)
    assert machine.releases[-1][0][2] == str(folder) and machine.timers
    assert json.loads((folder / STATE).read_text()) == state
    settings = json.loads((folder / nightly.SETTINGS).read_text())
    assert settings["files"] == {"per_night": 0}
    machine.copy.assert_not_called()
    machine.fill.assert_not_called()


@pytest.mark.parametrize("off", [OFF, OFF[:-1] + ', start: "07:30"}'])
def test_the_settings_turn_the_refresh_off(
    machine, folder, refresh_config, off
):
    installed(refresh_config)
    refresh_config.write_text(refresh_config.read_text().replace(REFRESH, off))
    installed(refresh_config)
    assert machine.releases[-1][0][2] == str(folder) and not machine.timers


def test_turning_off_the_refresh_also_stops_a_lone_hourly_check(
    machine, refresh_config
):
    installed(refresh_config)
    # The operator stopped the nightly timer before a repair.
    machine.timers, machine.hourly_only = False, True
    refresh_config.write_text(refresh_config.read_text().replace(REFRESH, OFF))
    installed(refresh_config)
    assert not machine.hourly_only


def test_a_machine_that_cannot_start_the_timers_says_so(
    machine, refresh_config
):
    """The site runs then, and the next run tries the timers again."""
    machine.no_manager = True
    for _ in range(2):
        status, _, err = invoke(refresh_config)
        assert status == 1 and "the timers of the refresh don't start" in err
        assert machine.helm[-1] == "deployed" and not machine.timers
    machine.no_manager = False
    installed(refresh_config)
    assert machine.timers


@pytest.mark.parametrize("switch", [REFRESH, OFF])
def test_a_release_that_fails_leaves_the_timers_on(
    machine, refresh_config, switch
):
    """For example, a night broke off, and its slot is still pending."""
    installed(refresh_config)
    refresh_config.write_text(
        refresh_config.read_text().replace(REFRESH, switch)
    )
    machine.fails = True
    assert invoke(refresh_config)[0] == 1 and machine.timers
    machine.fails = False
    installed(refresh_config)
    assert machine.timers == (switch == REFRESH)


def test_a_run_that_broke_off_leaves_no_timer_that_nobody_turns_off(
    machine, folder, refresh_config
):
    """The command ends as soon as systemd has the first timer."""

    def end():
        if machine.timers:
            raise KeyboardInterrupt

    machine.before = end
    status, _, err = invoke(refresh_config)
    assert status == 130 and machine.timers
    assert "step=install.refresh outcome=interrupted" in err.splitlines()[-1]
    machine.before = lambda: None
    refresh_config.write_text(refresh_config.read_text().replace(REFRESH, OFF))
    installed(refresh_config)
    assert not machine.timers and (folder / STATE).exists()


def test_vectors_of_another_image_keep_the_refresh_off(
    machine, folder, refresh_config
):
    """A refresh would mix the vectors of both images in one index."""
    refresh_config.write_text(refresh_config.read_text().replace(REFRESH, OFF))
    installed(refresh_config)
    machine.image = "ollama@sha256:" + "5" * 64
    refresh_config.write_text(refresh_config.read_text().replace(OFF, REFRESH))
    for _ in range(2):
        status, _, err = invoke(refresh_config)
        assert status == 1 and "the timers of the refresh don't start" in err
        assert machine.helm[-1] == "deployed" and not machine.timers
        assert (folder / units.COMPARED).read_text() == DIGEST


def test_the_check_says_that_an_update_stops_the_refresh(
    machine, file, refresh_config
):
    warning = "Warning: this version has another image of the embedding."
    assert warning not in invoke(refresh_config, "--check")[2]
    installed(refresh_config)
    assert warning not in invoke(refresh_config, "--check")[2]
    nightly.recipe_hash.published_recipes.return_value = {
        "filtered-embedding": "a" * 64
    }
    assert warning in invoke(refresh_config, "--check")[2]


def test_a_second_install_cannot_claim_the_timers_during_the_first(
    machine, folder, refresh_config, tmp_path
):
    with nightly.reserve_timers(tmp_path / "other"):
        assert "another site here has the nightly refresh" in refused(
            refresh_config, machine
        )
    assert not list(folder.iterdir())


def test_an_hourly_unit_alone_still_belongs_to_its_site(
    machine, folder, refresh_config
):
    installed(refresh_config)
    directory = units.user_unit_directory()
    service = directory / units.SERVICE
    hourly = directory / units.VISIBILITY
    rendered = units.render_units(
        inputs.ROOT,
        Path(sys.executable),
        Path("/srv/library") / nightly.SETTINGS,
        START,
    )
    hourly.write_bytes(rendered[units.VISIBILITY])
    service.unlink()
    machine.timers, machine.hourly_only = False, True
    as_new(machine)
    assert "another site here has the nightly refresh" in refused(
        refresh_config, machine
    )
    assert machine.hourly_only
    assert hourly.read_bytes() == rendered[units.VISIBILITY]


def test_two_sites_never_share_the_timers(machine, folder, refresh_config):
    """The units have fixed names, so the second site would take them away."""
    installed(refresh_config)
    unit = units.user_unit_directory() / units.SERVICE
    unit.write_text(unit.read_text().replace(str(folder), "/srv/library"))
    as_new(machine)
    reason = "another site here has the nightly refresh"
    assert reason in refused(refresh_config, machine)
    refresh_config.write_text(refresh_config.read_text().replace(REFRESH, OFF))
    installed(refresh_config)
    assert machine.timers


@pytest.mark.parametrize("missing", ["folder", "lingering"])
def test_without_two_commands_of_the_page_it_stops_first(
    machine, file, tmp_path, missing
):
    """Otherwise, nights would stop after the logout, or fail unseen."""
    if missing == "folder":
        (tmp_path / "result").rmdir()
    else:
        (tmp_path / pwd.getpwuid(os.getuid()).pw_name).unlink()
    text = file.read_text()
    file.write_text(text.replace(OFF, REFRESH))
    assert "isn't prepared for the nightly refresh" in refused(file, machine)
    file.write_text(text)
    installed(file)


def test_a_wrong_limit_for_the_files_stops_first(machine, refresh_config):
    text = refresh_config.read_text().replace(
        REFRESH, "refresh: {enabled: true, files: {night: 0}}"
    )
    refresh_config.write_text(text)
    error = refused(refresh_config, machine)
    assert "refresh.files: Unknown setting night (site.yaml: line " in error


@pytest.mark.parametrize("name", ["minutes", "mebibytes", "pause_seconds"])
def test_only_the_file_count_can_be_zero(machine, refresh_config, name):
    text = refresh_config.read_text().replace(
        REFRESH, f"refresh: {{enabled: true, files: {{{name}: 0}}}}"
    )
    refresh_config.write_text(text)
    assert f"files.{name}: expected an integer of 1 or more" in refused(
        refresh_config, machine
    )

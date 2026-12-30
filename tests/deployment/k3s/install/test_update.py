"""What a site already has decides whether the command may go on."""

import copy
import json
import os
import shutil
from unittest.mock import patch

import pytest
import yaml

from depositarai import eligibility
from depositarai.catalog import embedding
from depositarai.operations.deployment.install import (
    catalog,
    inputs,
    nightly,
    run,
)
from depositarai.operations.deployment.refresh.record import STATE
from depositarai.operations.deployment.release import commands
from depositarai.serialization import compact_json

from .stand_in_machine import (
    RECORD,
    as_new,
    installed,
    invoke,
    refused,
)


def test_install_keeps_the_previous_chart_label(machine, file):
    installed(file)
    machine.values["nameOverride"] = "depositarai-shadow"
    installed(file)
    assert machine.releases[-1][1]["nameOverride"] == "depositarai-shadow"


@pytest.mark.parametrize("label", ['""', "depositarai-shadow"])
def test_site_file_cannot_override_the_installed_selector(
    machine, file, label
):
    installed(file)
    machine.values["nameOverride"] = "depositarai-shadow"
    file.write_text(file.read_text() + f"\nnameOverride: {label}\n")
    machine.changes.clear()
    machine.releases.clear()
    assert "nameOverride: the commands set this" in refused(file, machine)


def test_reinstall_after_uninstall(machine, folder, file):
    installed(file)
    machine.helm.clear()
    machine.objects.pop(("service", "conversation-api"))
    shutil.disk_usage.return_value.free = 45_000_000_000
    installed(file)


def test_correcting_the_name_keeps_the_nights_and_withdrawals(
    machine, folder, refresh_config, monkeypatch
):
    original_site = os.environ["DEPOSITAR_SITE"]
    machine.record = {
        **RECORD,
        "site": original_site,
        "recipe": catalog.RECIPE_VERSION,
    }
    installed(refresh_config)
    state = (folder / STATE).read_bytes()
    listing = machine.objects["configmap", inputs.LISTS["withdrawals"]]
    listing["data"][eligibility.FILE_NAME] = (
        "00000000-0000-4000-8000-000000000001\n"
    )
    before = copy.deepcopy(listing)
    machine.copy.reset_mock()
    machine.fill.reset_mock()

    values = yaml.safe_load(refresh_config.read_text())
    values["site"]["name"] = {"zh": "公開資料", "en": "Public Data"}
    corrected = compact_json(values["site"]).decode()
    for text in (corrected, original_site):
        values["site"] = json.loads(text)
        refresh_config.write_text(yaml.safe_dump(values))
        monkeypatch.setenv("DEPOSITAR_SITE", text)
        installed(refresh_config)
        saved = catalog.read(folder, nightly.SETTINGS)
        assert saved["environment"]["DEPOSITAR_SITE"] == text
        assert saved["seed"]["bundle_id"] == RECORD["bundle_id"]
        assert catalog.read(folder, catalog.RECORD)["site"] == text
        assert (folder / STATE).read_bytes() == state
        assert machine.timers
        assert machine.objects["configmap", inputs.LISTS["withdrawals"]] == (
            before
        )
    machine.copy.assert_not_called()
    machine.fill.assert_not_called()


def test_retry_after_a_rename_stops_between_records(
    machine, folder, refresh_config, monkeypatch
):
    original_site = os.environ["DEPOSITAR_SITE"]
    machine.record = {
        **RECORD,
        "site": original_site,
        "recipe": catalog.RECIPE_VERSION,
    }
    installed(refresh_config)
    state = (folder / STATE).read_bytes()
    values = yaml.safe_load(refresh_config.read_text())
    values["site"]["name"]["en"] = "Library"
    renamed = compact_json(values["site"]).decode()
    refresh_config.write_text(yaml.safe_dump(values))
    monkeypatch.setenv("DEPOSITAR_SITE", renamed)
    write = nightly.build_records.write_record

    def interrupt(root, name, *args, **kwargs):
        if name == nightly.SETTINGS:
            raise KeyboardInterrupt
        return write(root, name, *args, **kwargs)

    with (
        patch.object(nightly.build_records, "write_record", interrupt),
    ):
        assert invoke(refresh_config)[0] == 130
    assert catalog.read(folder, catalog.RECORD)["site"] == renamed
    saved = catalog.read(folder, nightly.SETTINGS)
    assert saved["environment"]["DEPOSITAR_SITE"] == original_site

    installed(refresh_config)
    saved = catalog.read(folder, nightly.SETTINGS)
    assert saved["environment"]["DEPOSITAR_SITE"] == renamed
    assert catalog.read(folder, catalog.RECORD)["site"] == renamed
    assert (folder / STATE).read_bytes() == state
    assert machine.timers
    machine.copy.assert_called_once()
    machine.fill.assert_called_once()


def test_changed_source_refused_before_writes(
    machine, folder, refresh_config, monkeypatch
):
    installed(refresh_config)
    saved = folder / nightly.SETTINGS
    before = saved.read_bytes()
    original = json.loads(before)["environment"]["DEPOSITAR_SITE"]
    changed = json.loads(original)
    changed["filter"] = "organization:library"
    monkeypatch.setenv("DEPOSITAR_SITE", compact_json(changed).decode())
    refresh_config.write_text(
        refresh_config.read_text().replace(
            'filter: ""', 'filter: "organization:library"'
        )
    )
    count = len(machine.releases)
    code, _, error = invoke(refresh_config)
    assert code == 1 and "site changed: filter." in error
    assert "make-the-catalog-anew" in error
    assert saved.read_bytes() == before and len(machine.releases) == count


def test_install_rejects_an_old_record_even_on_the_same_slot(
    machine, folder, refresh_config
):
    installed(refresh_config)
    service = machine.objects["service", "conversation-api"]
    service["metadata"]["annotations"] = {
        "depositar.ai/catalog-switch": "newer"
    }
    before = (folder / STATE).read_bytes()
    as_new(machine)
    error = refused(refresh_config, machine)
    assert "k3s_refresh_journal_mismatch" in error
    assert (folder / STATE).read_bytes() == before


def test_update_checks_the_serving_catalog_before_preparing_the_site(
    machine, folder, refresh_config
):
    installed(refresh_config)
    active = json.loads((folder / STATE).read_text())["active"]
    machine.check_embedding.side_effect = ValueError(
        "catalog_embedding_mismatch"
    )
    with patch.object(run, "_prepare") as prepare:
        code, _, error = invoke(refresh_config)
    assert code == 1 and "catalog_embedding_mismatch" in error
    prepare.assert_not_called()
    machine.check_embedding.assert_called_once_with(
        active, embedding.MODEL_DIGEST
    )


def test_first_install_needs_room_before_claiming_the_folder(
    machine, folder, file
):
    shutil.disk_usage.return_value.free -= 1
    code, _, error = invoke(file)
    assert code == 1 and "1 byte" in error and "Make room" in error
    assert not list(folder.iterdir()) and not machine.releases
    shutil.disk_usage.return_value.free += 1
    installed(file)
    shutil.disk_usage.return_value.free = 0
    installed(file)


@pytest.mark.parametrize("flags", [(), ("--check",)])
def test_restart_rejects_missing_and_stateful_targets(machine, file, flags):
    for name in ("public-edge", "session-redis", "missing"):
        values = yaml.safe_load(file.read_text())
        values["restartNonce"] = {name: "restart-1"}
        file.write_text(yaml.safe_dump(values))
        code, _, err = invoke(file, *flags)
        assert code == 1 and "restartNonce" in err
        assert not machine.changes


def test_restart_only_reaches_the_final_web_pod(machine, file):
    file.write_text(file.read_text() + "restartNonce: {web: restart-1}\n")
    assert invoke(file, "--check")[0] == 0
    installed(file)
    _, _, _, manifests, _ = run.check_site(file, preview=True)
    first, final = map(commands._deployments, manifests)
    assert "web" not in first
    annotations = commands._template(final["web"])["metadata"]["annotations"]
    assert annotations["io.depositar.ai/restart-nonce"] == "restart-1"


@pytest.mark.parametrize("key", ["withdrawals", "entryMode"])
def test_reinstall_never_resets_a_missing_switch(machine, file, key):
    installed(file)
    name = machine.values["inputs"][key]
    saved = machine.objects.pop(("configmap", name))
    as_new(machine)
    error = refused(file, machine)
    assert f"Restore the ConfigMap {name}" in error
    assert ("configmap", name) not in machine.objects
    machine.objects["configmap", name] = saved
    installed(file)
    assert machine.objects["configmap", name] == saved

"""What a site already has decides whether the command may go on."""

import json
import shutil
from unittest.mock import patch

import pytest
import yaml

from depositarai.operations.deployment.install import (
    nightly,
    run,
)
from depositarai.operations.deployment.refresh.record import (
    STATE,
)
from depositarai.operations.deployment.release import (
    commands,
)
from depositarai.serialization import compact_json

from .stand_in_machine import (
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
    assert code == 1 and "make-the-catalog-anew" in error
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
    machine.check_embedding.assert_called_once_with(active, run.MODEL_DIGEST)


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

"""A dataset that was withdrawn stays hidden, whatever an installation does."""

import copy
import json
import sys
import unittest
from unittest.mock import patch

import pytest

from depositarai import eligibility
from depositarai.operations import cli
from depositarai.operations.deployment.install import (
    inputs,
    nightly,
    run,
)
from depositarai.operations.deployment.refresh import visibility
from depositarai.operations.deployment.refresh.record import (
    STATE,
)
from depositarai.operations.deployment.release import (
    units,
)

from .stand_in_machine import (
    RECORD,
    installed,
    invoke,
    later,
    refused,
)


def test_reinstall_preserves_the_withdrawal_list(machine, file):
    installed(file)
    names = machine.values["inputs"]
    assert names["withdrawals"] == "withdrawals"
    listing = machine.objects.pop(("configmap", names.pop("withdrawals")))
    listing["metadata"]["name"] = "eligibility"
    names["eligibility"] = "eligibility"
    machine.objects["configmap", "eligibility"] = listing
    machine.objects["configmap", "withdrawals"] = {"data": {}}
    installed(file)
    assert machine.values["inputs"]["withdrawals"] == "eligibility"
    assert machine.objects["configmap", "withdrawals"] == {"data": {}}
    assert machine.objects["configmap", "eligibility"] == listing


@pytest.mark.parametrize("other", ["absent", "same", "different"])
def test_uninstalled_site_keeps_withdrawals(machine, file, other):
    installed(file)
    listing = machine.objects.pop(("configmap", "withdrawals"))
    listing["metadata"]["name"] = "eligibility"
    dataset = "a" * 8 + "-aaaa-aaaa-aaaa-" + "a" * 12
    entry = {"evidence": "manual", "observed_at": "2026-01-01T00:00:00Z"}
    listing["data"][eligibility.FILE_NAME] = eligibility.encode(
        1, {dataset: entry}
    ).decode()
    machine.objects["configmap", "eligibility"] = listing
    if other != "absent":
        copy_of_list = copy.deepcopy(listing)
        copy_of_list["metadata"]["name"] = "withdrawals"
        if other == "different":
            copy_of_list["data"][eligibility.FILE_NAME] = eligibility.encode(
                0, {}
            ).decode()
        machine.objects["configmap", "withdrawals"] = copy_of_list

    machine.helm.clear()
    machine.objects.pop(("service", "conversation-api"))
    machine.changes.clear()
    machine.releases.clear()
    if other == "different":
        error = refused(file, machine)
        assert "eligibility and withdrawals differ" in error
        assert "remove eligibility" in error
        return
    installed(file)
    name = machine.values["inputs"]["withdrawals"]
    assert name == ("eligibility" if other == "absent" else "withdrawals")
    assert machine.objects["configmap", name]["data"] == listing["data"]
    assert (("configmap", "withdrawals") in machine.objects) == (
        other == "same"
    )


def test_interruption_after_own_uninstall_keeps_the_old_list(machine, file):
    installed(file)
    listing = machine.objects.pop(("configmap", "withdrawals"))
    listing["metadata"]["name"] = "eligibility"
    names = machine.values["inputs"]
    names.pop("withdrawals")
    names["eligibility"] = "eligibility"
    machine.objects["configmap", "eligibility"] = listing

    def interrupt():
        if not machine.helm:
            raise KeyboardInterrupt

    with later(machine, 366):
        machine.before = interrupt
        assert invoke(file)[0] == 130
        assert "uninstall" in machine.changes and not machine.helm
        machine.before = lambda: None
        installed(file)
    assert machine.values["inputs"]["withdrawals"] == "eligibility"
    assert ("configmap", "withdrawals") not in machine.objects


def test_withdraw_on_a_site_without_timers(machine, folder, file):
    installed(file)
    config = folder / nightly.SETTINGS
    settings = json.loads(config.read_text())
    assert settings["environment"]["SITE_NAMESPACE"] == run.NAMESPACE
    assert settings["root"] == str(folder)
    assert settings["seed"]["manifest"] == RECORD["manifest"]
    assert not (folder / STATE).exists()
    assert not units.user_unit_directory().exists()
    name = inputs.LISTS["withdrawals"]
    listing = machine.objects["configmap", name]
    listing["metadata"].update(uid="list", resourceVersion="1")
    dataset = "00000000-0000-4000-8000-000000000001"

    def publish(*args, body):
        assert args[:3] == ("patch", "configmap", name)
        listing["data"][eligibility.FILE_NAME] = body[-1]["value"]

    cluster = unittest.mock.Mock()
    cluster.deadline = float("inf")
    pod = {
        "containers": [
            {
                "volumeMounts": [
                    {
                        "name": "eligibility",
                        "readOnly": True,
                        "mountPath": str(eligibility.CONTAINER_ROOT),
                    }
                ]
            }
        ],
        "volumes": [{"name": "eligibility", "configMap": {"name": name}}],
    }
    deployment = {"spec": {"template": {"spec": pod}}}
    service = machine.objects["service", "conversation-api"]
    service["metadata"] = {"uid": "fixture-service"}
    cluster.get.side_effect = [
        service,
        deployment,
        listing,
    ]
    cluster.endpoints.return_value = [cluster.target.return_value]
    cluster.version.return_value = {
        "catalog_manifest_sha256": RECORD["manifest"]
    }
    cluster.call.side_effect = publish
    with (
        patch.object(
            visibility.refresh_cluster, "Cluster", return_value=cluster
        ),
        patch.object(
            visibility,
            "catalog_datasets",
            return_value={dataset: visibility.Dataset("a", "a", "a")},
        ),
        patch.object(visibility.refresh_export, "replace_outdated"),
        patch.object(sys, "argv", ["depositarai.py"]),
    ):
        assert (
            cli.main(
                ["withdrawals", str(config), "add", "--dataset-name", "a"]
            )
            == 0
        )
    installed(file)
    cluster.target.assert_called_once_with(
        {**settings["seed"], "slot": "first"}
    )
    saved = machine.objects["configmap", name]["data"][eligibility.FILE_NAME]
    assert eligibility.parse(saved.encode()).ids == {dataset}
    assert not machine.timers and not (folder / STATE).exists()

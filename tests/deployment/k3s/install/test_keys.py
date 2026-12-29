"""The keys and passwords that the command makes, keeps and changes."""

import base64
import os
import re
from pathlib import Path
from unittest.mock import patch

import pytest

from depositarai.operations.deployment.install import (
    inputs,
    run,
)
from depositarai.operations.deployment.release import (
    settings,
)
from depositarai.operations.shared import openssl
from depositarai.secrets import read_secret

from .stand_in_machine import (
    RECORD,
    as_new,
    installed,
    invoke,
    refused,
    tree,
)


def test_refused_rotation_writes_nothing(machine, folder, refresh_config):
    installed(refresh_config)
    machine.values["inputs"]["sessionsCredentials"] = "operator"
    before = tree(folder)
    as_new(machine)
    for name in (
        "edge-key",
        "model-key",
        "api_key@2",
        "api_key",
        "session_redis_password",
    ):
        status, _, err = invoke(refresh_config, "--rotate", name)
        assert status and name not in err
        assert tree(folder) == before and not machine.changes


def test_only_one_key_that_install_made_is_changed(machine, folder, file):
    installed(file)
    name, key = "session_redis_password", folder / "private/api_key"
    foreign = inputs.secret("sessionsCredentials", {"other": b"words"})
    ref = foreign["metadata"]["name"]
    machine.objects["secret", ref] = foreign
    made = machine.values["inputs"]["sessionsCredentials"]

    def refuses(reason, *flags):
        before = tree(folder)
        as_new(machine)
        status, _, err = invoke(file, *flags)
        assert status and reason in err
        assert tree(folder) == before and not machine.changes

    refuses("one key at a time", "--rotate", "api_key", "--rotate", name)
    machine.values["inputs"]["sessionsCredentials"] = ref
    refuses("Choose a key made by install", "--rotate", name)
    machine.values["inputs"]["sessionsCredentials"] = made
    saved = key.read_bytes()
    key.unlink()
    refuses("Choose a key made by install", "--rotate", "api_key")
    inputs.write(key, saved.decode())
    status, out, _ = invoke(file, "--rotate", "api_key")
    assert not status and out.endswith("now uses the new api_key.\n")
    assert key.read_bytes() != saved


@pytest.mark.parametrize("suffix", ["", ".zh-TW"])
def test_the_guide_names_each_key_that_can_change(suffix):
    page = (inputs.ROOT / f"docs/guide/operations{suffix}.md").read_text()
    [section] = re.findall(
        r"install --rotate (?s:.*?)(?=\n## )", page, re.MULTILINE
    )
    names = {
        name
        for cell in re.findall(r"^\| (`.*?) \|", section, re.MULTILINE)
        for name in re.findall(r"`([^`]+)`", cell)
    }
    assert names == run.ROTATIONS.keys()


def test_a_stopped_rotation_names_the_way_on(machine, file):
    installed(file)
    with patch.object(inputs, "make_files", side_effect=KeyboardInterrupt):
        status, _, err = invoke(file, "--rotate", "api_key")
        assert status == 130
        assert "Install without --rotate goes on from here." in err
        _, _, err = invoke(file)
        assert "The same command goes on from here." in err


@pytest.mark.parametrize("stop", ["before", "after", "release"])
def test_resume_rotation(machine, folder, file, stop):
    installed(file)
    key = folder / "private/site/native-gateway.key"
    original_key = key.read_bytes()
    replace = os.replace

    def interrupt(source, target, **options):
        if target == key.name and stop == "before":
            raise SystemExit(137)
        replace(source, target, **options)
        if target == key.name and stop == "after":
            raise SystemExit(137)

    machine.fails = stop == "release"
    with patch.object(os, "replace", side_effect=interrupt):
        status, out, _ = invoke(file, "--rotate", "native-gateway")
    assert status == (1 if machine.fails else 137)
    assert "now uses" not in out
    saved = key.read_bytes()
    assert (saved == original_key) == (stop == "before")
    machine.fails = False
    installed(file)
    ref = machine.values["inputs"]["gatewayTLS"]
    data = machine.objects["secret", ref]["data"]
    cert = base64.b64decode(data["native-gateway.pem"])
    assert saved.startswith(key.read_bytes())
    assert base64.b64decode(data[key.name]) == key.read_bytes()
    assert openssl.run("x509", "-pubkey", "-noout", data=cert) == openssl.run(
        "pkey", "-pubout", data=key.read_bytes()
    )
    values = settings._release_values(
        "site", folder, ["-f", str(folder / "values.json"), "-f", str(file)]
    )
    assert not values["publicEntry"]["enabled"]


def test_every_password_is_new_and_nobody_else_can_read_it(
    machine, folder, file
):
    out = installed(file)
    private = folder / "private"
    passwords = {read_secret(private / name) for name in inputs.PASSWORDS}
    assert len(passwords) == len(inputs.PASSWORDS)
    shown = out + str(machine.programs)
    assert not [value for value in passwords if value in shown]
    for path in folder.rglob("*"):
        # Only the words of the search are public.
        if folder / "dictionary" not in (path, *path.parents):
            assert not path.stat().st_mode & 0o077, path


def test_the_cluster_gets_the_files_of_the_folder(machine, folder, file):
    installed(file)
    names = machine.releases[-1][1]["inputs"]
    for key, files in inputs.SECRETS.items():
        data = machine.objects["secret", names[key]]["data"]
        assert data == {
            Path(name).name: base64.b64encode(
                (folder / "private" / name).read_bytes()
            ).decode()
            for name in files
        }
    row = machine.objects["secret", names["queryCredentials"]]
    value = base64.b64decode(row["data"]["index_query_password"])
    assert value.decode() == RECORD["bundle_id"]


@pytest.mark.parametrize("key", inputs.SECRETS)
def test_a_deleted_secret_returns_from_the_private_files(
    machine, folder, file, key
):
    installed(file)
    name = machine.values["inputs"][key]
    original = machine.objects.pop(("secret", name))
    private = {
        Path(path).name: (folder / "private" / path).read_bytes()
        for path in inputs.SECRETS[key]
    }

    installed(file)
    assert machine.values["inputs"][key] == name
    restored = machine.objects["secret", name]
    assert restored == original
    assert {
        name: base64.b64decode(data) for name, data in restored["data"].items()
    } == private


def test_an_operator_change_to_index_users_survives_reinstallation(
    machine, folder, file
):
    installed(file)
    users = folder / "private/internal_users.yml"
    changed = users.read_bytes() + b"\n"
    users.write_bytes(changed)
    installed(file)
    name = machine.releases[-1][1]["inputs"]["catalogTLS"]
    data = machine.objects["secret", name]["data"]
    assert base64.b64decode(data["internal_users.yml"]) == changed


@pytest.mark.parametrize(
    ("kind", "name"),
    [
        ("Secret", "catalogtls"),
        ("Secret", "entrycredentials"),
        ("Secret", "querycredentials"),
        ("ConfigMap", "catalogsettings"),
    ],
)
def test_an_error_never_shows_a_password(machine, folder, file, kind, name):
    machine.refused = name
    status, out, err = invoke(file)
    assert status == 1
    assert f"Kubernetes didn't store the {kind} {name}-" in err
    # The reason stays, unless it can have the values of a Secret.
    assert ("The request is invalid" in err) == (kind != "Secret")
    shown = out + err
    for row in inputs.objects(folder).values():
        if row["kind"] == "Secret":
            assert not [
                value for value in row["data"].values() if value in shown
            ]


@pytest.mark.parametrize("text", ["password\n", "", "g" * 64])
def test_a_weak_password_stops_first(machine, folder, file, text):
    installed(file)
    machine.releases.clear()
    machine.changes.clear()
    (folder / "private/api_key").write_text(text)
    assert "api_key" in refused(file, machine)


def test_a_password_for_everybody_stops_first(machine, folder, file):
    installed(file)
    machine.releases.clear()
    machine.changes.clear()
    (folder / "private/redis-password").chmod(0o644)
    assert "redis-password" in refused(file, machine)


def test_a_missing_key_stops_before_anything_is_made(machine, folder, file):
    machine.objects["secret", "model-key"]["data"].clear()
    status, _, err = invoke(file)
    assert status == 1 and "the Secret named by keySecret has no key" in err
    assert not (folder / "private/api_key").exists()

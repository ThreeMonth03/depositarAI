"""A run replaces each certificate that expires soon."""

import base64
import functools
import json
import os
import subprocess
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

from depositarai.operations.deployment import certificate_check, tls
from depositarai.operations.deployment.install import (
    inputs,
    nightly,
)
from depositarai.operations.deployment.refresh import cluster
from depositarai.operations.deployment.refresh import run as refresh
from depositarai.operations.shared import openssl

from .stand_in_machine import (
    as_new,
    installed,
    later,
    refused,
    tree,
)


@pytest.mark.parametrize("embedded", [True, False])
def test_renewed_server_leaves_the_refresh_copy_expiring(
    machine, refresh_config, folder, tmp_path, capsys, embedded
):
    def issue():
        return openssl.run(
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-subj",
            "/CN=fixture",
            "-days",
            "365",
            "-keyout",
            os.devnull,
        )

    def view(words, _options):
        assert words[1:10] == [
            "--kubeconfig",
            str(config_file),
            "--namespace",
            cluster.NAMESPACE,
            "config",
            "view",
            "--minify",
            "--flatten",
            "--raw",
        ]
        user = json.loads(Path(words[2]).read_bytes())["users"][0]["user"]
        if "client-certificate-data" in user:
            return user["client-certificate-data"].encode()
        return base64.b64encode(
            (config_file.parent / user["client-certificate"]).read_bytes()
        )

    config_file = tmp_path / "kubeconfig"
    copy_file = tmp_path / "copy"
    copy_file.write_bytes(issue())
    user = (
        {
            "client-certificate-data": base64.b64encode(
                copy_file.read_bytes()
            ).decode()
        }
        if embedded
        else {"client-certificate": copy_file.name}
    )
    config_file.write_text(json.dumps({"users": [{"user": user}]}))
    with patch.dict(os.environ, KUBECONFIG=str(config_file)):
        installed(refresh_config)
    config = folder / nightly.SETTINGS
    server = tmp_path / "server"
    with later(machine, 345):
        server.write_bytes(issue())
        assert not inputs.ends(server.read_bytes(), timedelta(days=90))
        assert inputs.ends(copy_file.read_bytes(), timedelta(days=30))
        capsys.readouterr()
        with (
            patch.object(refresh, "run", return_value={"status": "unchanged"}),
            # The simulated refresh has no routed SQLite export.
            patch.object(refresh.refresh_export, "write") as publish,
            patch.object(machine, "kubectl_", side_effect=view),
            patch.dict(os.environ, KUBECONFIG=str(server)),
        ):
            assert (
                refresh.main([str(config), "--record-scheduled-result"]) == 0
            )
        publish.assert_called_once_with(
            config, unittest.mock.ANY, scheduled=True
        )
        output = capsys.readouterr()
        report = json.loads(output.out)
        assert report["status"] == "unchanged"
        assert report["kubeconfig"] == {
            "code": "refresh_certificate_expiring",
            "days_left": 20,
        }
        record = json.loads(nightly.status.STATUS_FILE.read_bytes())
        assert record["kubeconfig"] == report["kubeconfig"]
        assert nightly.status.check() == "ok"
        assert nightly.status.check_certificate() == (
            "refresh_certificate_expiring"
        )


def test_two_runs_a_year_keep_all_certificates(machine, folder, monkeypatch):
    """No release refuses one, also if each run comes a month late."""
    # Only the date encoded in the PEM is fixed. Both programs still
    # compare it with the clock of each simulated day.
    expiry = functools.cache(openssl.expiry)
    monkeypatch.setattr(inputs, "expiry", expiry)
    monkeypatch.setattr(openssl, "expiry", expiry)
    gap, authorities = 184 + 31, set()
    for day in range(0, 12 * 365, gap):
        with later(machine, day):
            inputs.make_files(folder)
        secrets = {
            row["metadata"]["name"]: row
            for row in inputs.objects(folder).values()
            if row["kind"] == "Secret"
        }
        mounts = [{"name": name} for name in secrets]
        volumes = [
            {"name": name, "secret": {"secretName": name}} for name in secrets
        ]
        spec = {"containers": [{"volumeMounts": mounts}], "volumes": volumes}
        # The same certificates are in use until the next run.
        for then in (day, day + gap):
            report = certificate_check.inspect(
                [{"kind": "Pod", "spec": spec}],
                secrets.get,
                now=datetime.now(timezone.utc) + timedelta(then),
            )
            assert report["code"] == "ok", (then, report)
        authorities.add((folder / "private/index-ca/root-ca.pem").read_bytes())
    # A CA is valid for ten years, and stays for more than seven.
    assert len(authorities) == 2


@pytest.mark.parametrize(
    ("group", "name"),
    [("site", "public-entry"), ("hop", "public-edge-hop")],
)
def test_renew_each_expiring_certificate(machine, folder, file, group, name):
    installed(file)
    private = folder / "private"
    peers = tls.NATIVE_PEERS if group == "site" else tls.ENTRY_HOP_PEERS
    fresh = folder / "fresh"
    with later(machine, 335):
        tls.issue_generation(private / f"{group}-ca", fresh, peers, days=365)
        for path in fresh.glob(f"{name}.*"):
            path.replace(private / group / path.name)
    with later(machine, 355):
        installed(file)
        for peer in peers:
            pem = (private / group / f"{peer}.pem").read_bytes()
            assert not inputs.ends(pem, inputs.RENEW)


@pytest.mark.parametrize(
    "key",
    [
        "site/native-gateway.key",
        "hop/public-edge-hop.key",
        "index/node-key.pem",
    ],
)
def test_install_makes_only_a_lost_key_again(machine, folder, file, key):
    installed(file)
    lost = folder / "private" / key
    lost.with_name("notes").write_text("of the operator")
    before = tree(folder / "private")
    lost.unlink()
    installed(file)
    after = tree(folder / "private")
    pem = "node.pem" if lost.parent.name == "index" else f"{lost.stem}.pem"
    assert before.keys() == after.keys()
    assert {name for name in after if after[name] != before[name]} == {
        Path(key),
        Path(key).with_name(pem),
    }


def test_a_new_ca_keeps_the_files_of_others(machine, folder, file):
    installed(file)
    notes = [
        path / "notes"
        for path in (folder / "private").iterdir()
        if path.is_dir()
    ]
    assert len(notes) == 6
    for note in notes:
        note.write_text("of the operator")
    before = tree(folder / "private")
    with later(machine, 3100):
        inputs.make_files(folder)
    after = tree(folder / "private")
    assert before.keys() == after.keys()
    assert {note.read_text() for note in notes} == {"of the operator"}
    for name in after:
        if name.suffix in (".pem", ".key"):
            assert after[name] != before[name]


@pytest.mark.parametrize(
    ("key", "pem"),
    [
        ("site/native-gateway.key", "site/native-gateway.pem"),
        ("index/node-key.pem", "index/node.pem"),
    ],
)
def test_a_key_of_another_certificate_stops(machine, folder, file, key, pem):
    installed(file)
    private = folder / "private"
    # Somebody took it from the wrong backup.
    (private / key).write_bytes(
        (private / "hop/public-edge-hop.key").read_bytes()
    )
    before = tree(private)
    as_new(machine)
    error = refused(file, machine)
    assert f"{private / key} and {private / pem} don't belong" in error
    assert tree(private) == before
    # The advice of the handbook
    (private / key).unlink()
    installed(file)


def test_a_new_certificate_is_not_replaced(machine, folder, file):
    installed(file)
    names = machine.releases[-1][1]["inputs"]
    with later(machine, 60):
        installed(file)
    assert machine.releases[-1][1]["inputs"] == names


@contextmanager
def broken_openssl(machine, error):
    """Let no look at a certificate succeed."""
    real = machine.real

    def answer(words, **options):
        if words[0] == "openssl" and {"verify", "-noout"} & {*words}:
            raise error
        return real(words, **options)

    machine.real = answer
    yield
    machine.real = real


@pytest.mark.parametrize(
    "error",
    [
        FileNotFoundError(2, "No such file or directory", "openssl"),
        subprocess.TimeoutExpired("openssl", 15),
    ],
)
def test_without_openssl_nothing_is_replaced(machine, folder, file, error):
    installed(file)
    before = tree(folder / "private")
    as_new(machine)
    with broken_openssl(machine, error):
        assert "local_tls_openssl_failed" in refused(file, machine)
    assert tree(folder / "private") == before

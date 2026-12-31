"""A withdrawal that fails names its cause and the way on."""

import json
import re
import sys
from pathlib import Path

import pytest

from depositarai import eligibility
from depositarai.operations import refresh_policy
from depositarai.operations.deployment.refresh import (
    cluster as refresh_cluster,
)
from depositarai.operations.deployment.refresh import export as refresh_export
from depositarai.operations.deployment.refresh import record as journal
from depositarai.operations.deployment.refresh import status
from depositarai.operations.deployment.refresh import visibility as watchdog
from tests.support.handbook import PAGES
from tests.support.private_files import private_text

from .stand_in_list import IDS

# What kubectl prints, from a server that refuses each request.
REFUSED = "The connection to the server 127.0.0.1:6443 was refused - did you"
UNREACHABLE = "Unable to connect to the server: dial tcp 127.0.0.1:6443: "
LOGGED_OUT = "error: You must be logged in to the server (Unauthorized)"
EXPIRED = "Unable to connect to the server: x509: certificate has expired"
NO_FILE = "error: stat /fixture/kubeconfig: no such file or directory"
FORBIDDEN = "Error from server (Forbidden): unknown"
# The answer names the user, and a name can look like another cause.
FORBIDDEN_NAME = FORBIDDEN + ' User "x509:fixture" cannot get services'
NOT_FOUND = "Error from server (NotFound): the server could not find it"


@pytest.fixture
def withdraw(tmp_path, monkeypatch, capsys):
    """Return a function that breaks one thing and runs the command."""
    monkeypatch.setattr(status, "STATUS_FILE", tmp_path / "last-run.json")
    root, tools = tmp_path / "root", tmp_path / "bin"
    root.mkdir(mode=0o700)
    tools.mkdir()
    key, config = tmp_path / "key", tmp_path / "config.json"
    monkeypatch.setenv("PATH", f"{tools}:/usr/bin:/bin")

    def run(
        answer="", *, record=None, missing=None, dataset_id=IDS[0], **settings
    ):
        private_text(key, "a" * 64)
        files = {"root": str(root), "api_key": str(key), "kubeconfig": "k"}
        config.write_text(json.dumps({"seed": {}} | files | settings))
        if record is not None:
            private_text(root / journal.STATE, json.dumps(record))
        kubectl = tools / "kubectl"
        kubectl.write_text(f"#!/bin/sh\necho '{answer}' >&2\nexit 1\n")
        kubectl.chmod(0o700)
        if missing:
            (tmp_path / missing).unlink()
        arguments = [str(config), watchdog.WITHDRAW]
        arguments += ["--dataset-id", dataset_id]
        monkeypatch.setattr(sys, "argv", ["withdrawals", *arguments])
        assert watchdog.main() == 1
        line, *others = capsys.readouterr().err.splitlines()
        message, *remaining = others
        assert message
        assert all(
            "k3s_refresh_catalog_file_failed" in row for row in remaining
        )
        return json.loads(line.removeprefix("<3>"))

    return run


@pytest.mark.parametrize(
    ("broken", "stage", "cause"),
    [
        ({"missing": "config.json"}, "config", "settings_unreadable"),
        ({"root": None}, "config", "settings_unreadable"),
        (
            {"root": None, "dataset_id": "wrong"},
            "config",
            "settings_unreadable",
        ),
        ({"root": "/fixture"}, "initialize", "refresh_root_unusable"),
        ({"root": __file__}, "initialize", "refresh_root_unusable"),
        ({"missing": "key"}, "read_key", "api_key_unreadable"),
        ({"record": {"pending": {}}}, "verify_active", "slot_pending"),
        ({"record": {}}, "verify_active", "site_differs_from_record"),
        ({"answer": REFUSED}, "verify_active", "kubernetes_unreachable"),
        ({"answer": UNREACHABLE}, "verify_active", "kubernetes_unreachable"),
        ({"answer": LOGGED_OUT}, "verify_active", "kubeconfig_unusable"),
        ({"answer": EXPIRED}, "verify_active", "kubeconfig_unusable"),
        ({"answer": NO_FILE}, "verify_active", "kubeconfig_unusable"),
        ({"answer": FORBIDDEN}, "verify_active", "kubernetes_right_missing"),
        (
            {"answer": FORBIDDEN_NAME},
            "verify_active",
            "kubernetes_right_missing",
        ),
        ({"answer": NOT_FOUND}, "verify_active", "kubectl_failed"),
        ({"missing": "bin/kubectl"}, "verify_active", "kubectl_failed"),
    ],
)
def test_a_failed_withdrawal_names_its_cause(withdraw, broken, stage, cause):
    report = withdraw(**broken)
    assert (report["status"], report["reason"]) == (
        "failed",
        "k3s_visibility_blocked",
    )
    assert (report["stage"], report["cause"]) == (stage, cause)
    page = "withdraw-a-dataset.md#if-it-cant-be-taken-out"
    assert page in report["next_step"]
    assert report["next_step"].startswith(
        "The program stopped before its end, so the site may still use an "
        "older list of withdrawn datasets. "
        f"{refresh_policy._VISIBILITY[cause]} "
    )
    if cause == "settings_unreadable":
        assert "refresh-settings.json" in report["next_step"]
    if cause == "site_differs_from_record":
        assert "refresh.json" in report["next_step"]


def test_a_damaged_catalog_is_a_cause_too(withdraw, tmp_path, monkeypatch):
    active = {
        "bundle_path": str(tmp_path / "bundle"),
        "bundle_id": "fixture",
        "manifest": "0" * 64,
    }
    Path(active["bundle_path"]).mkdir()
    listed = {eligibility.FILE_NAME: eligibility.encode(0, {}).decode()}
    monkeypatch.setattr(
        watchdog,
        "routed_inputs",
        lambda *_, **kw: watchdog.RoutedInputs(active, "list"),
    )
    monkeypatch.setattr(
        refresh_cluster.Cluster, "get", lambda *_: {"data": listed}
    )
    older = refresh_export.offered(tmp_path / "root")
    older.parent.mkdir(parents=True)
    older.touch()
    report = withdraw()
    assert (report["stage"], report["cause"]) == (
        "read_catalog",
        "catalog_unreadable",
    )
    # Nobody knows whether it fits the catalog, so nobody can download it.
    assert not older.exists()


def test_the_handbook_has_an_answer_for_each_cause():
    causes = {*watchdog.CAUSES.values(), "slot_pending", "kubectl_failed"}
    causes |= {cause for _, cause in watchdog.KUBECTL_CAUSES}
    row = re.compile(
        r"^\| `(\w+)` \| \w[^|]+ \| [\w\[`][^|]+ \|$", re.MULTILINE
    )
    for page in ("withdraw-a-dataset.md", "withdraw-a-dataset.zh-TW.md"):
        rows = row.findall((PAGES / page).read_text())
        assert causes - set(rows) == set(), page


def test_a_recovery_has_an_answer_for_each_result_of_the_check():
    results = {*watchdog.INCOMPLETE, "anomaly", "skipped", "failed"}
    for page in ("recovery.md", "recovery.zh-TW.md"):
        text = (PAGES / page).read_text()
        rows = re.findall(r"^\| (`.+?) \| \S[^|]+ \|$", text, re.MULTILINE)
        named = re.findall(r"`(\w+)`", " ".join(rows))
        assert results - {*named} == set(), page

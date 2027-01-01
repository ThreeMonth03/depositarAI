"""The command finds the site, its release, its cluster and its timers."""

import json
import os
import pwd
import subprocess
from pathlib import Path

import pytest

from depositarai.operations import cli
from depositarai.operations.deployment import storage
from depositarai.operations.deployment.refresh import (
    inspection,
    record,
)

from .stand_in_site import COMMIT, SECRET, report


def test_a_release_checks_its_own_volume_folders(site, capsys, monkeypatch):
    site.install = False

    def check(folder, *, volumes):
        assert folder is None
        assert volumes["index"] == site.root / "data-index-opensearch-search-0"
        assert (
            volumes["sessions"] == site.root / "data-sessions-session-redis-0"
        )
        assert volumes["quota"] == site.root / "data-quota-quota-redis-0"
        return "disk_index_unavailable"

    monkeypatch.setattr(storage, "check", check)
    assert report(capsys)["disk"] == "disk_index_unavailable"


def test_missing_environment_uses_the_fallback_namespace(site, monkeypatch):
    monkeypatch.setenv("SITE_NAMESPACE", "library")
    data = json.loads(site.config.read_bytes())
    del data["environment"]
    site.write(site.config, data)
    namespace, _, _ = inspection.settings_file(site.config)
    assert namespace == "depositarai-shadow"


def test_install_without_unit(site, capsys):
    site.enabled = False
    result = report(capsys)
    assert result["method"] == "install"
    assert result["settings_folder"] == str(site.root)
    assert result["namespace"] == "library"
    assert result["release"] == "books"
    assert result["site_lease"] == "/example/lease"
    assert result["refresh_account"] == pwd.getpwuid(os.getuid()).pw_name
    assert result["commit"] == COMMIT
    assert result["since"] == "2026-01-01T02:00:00+00:00"
    assert result["slot"] == "seed"
    assert result["catalog_day"] == "2026-01-02"
    assert result["entry"] == "private"
    assert result["summaries"] is False
    assert result["timer"] == "off" and result["next_refresh"] is None
    assert "settings enable the refresh" in result["hint"]


@pytest.mark.parametrize("stored_root", [True, False])
def test_refresh_settings_outside_the_site_folder(
    site, capsys, monkeypatch, stored_root
):
    site.chart = "depositarai-shadow" if stored_root else site.chart
    site.config = site.config.rename(site.root / "settings.json")
    site.unit.write_text(
        "[Service]\nExecStart=/python -I -B /scripts/depositarai.py "
        f'k3s-refresh "{site.config}" --record-scheduled-result\n'
    )
    folder = site.root.parent / "site"
    folder.mkdir()
    original = site.helm

    def values(words):
        data = original(words)
        if "values" in words:
            data["storage"]["folder"] = str(folder)
            data["refresh"] = {"user": "reader"}
            if stored_root:
                data["refresh"]["root"] = str(site.root)
        return data

    monkeypatch.setattr(site, "helm", values)
    checked = []

    def check(folder, *, volumes):
        checked.append((folder, volumes))
        return "ok"

    monkeypatch.setattr(storage, "check", check)
    for args in ([], [str(site.config)]):
        result = report(capsys, *args)
        assert result["method"] == "releases"
        assert result["refresh_root"] == str(site.root)
        assert result["refresh_config"] == str(site.config)
        assert result["last_refresh"]["status"] == "failed"
        assert result["catalog_day"] == site.seed["catalog_day"]
        assert checked.pop() == (str(folder), {"cache": site.root / "cache"})


@pytest.mark.parametrize("foreign", ["namespace", "root"])
def test_unrelated_timer_cannot_select_the_installation_or_disk(
    site, capsys, monkeypatch, foreign
):
    site.config = site.config.rename(site.root / "settings.json")
    data = json.loads(site.config.read_text())
    if foreign == "namespace":
        data["environment"]["SITE_NAMESPACE"] = "other"
    else:
        data["root"] = str(site.root.parent / "other")
    site.write(site.config, data)
    monkeypatch.setattr(inspection, "_config_from_unit", lambda: site.config)
    checked = []
    monkeypatch.setattr(
        storage,
        "check",
        lambda folder, **kw: checked.append((folder, kw)) or "ok",
    )
    result = report(capsys)
    assert result["method"] == "install"
    assert checked == [(str(site.root), {})]


def test_releases_from_service(site, capsys):
    site.install = False
    site.chart = "depositarai-shadow"
    site.unit.write_text(
        "[Service]\nExecStart=/python -I -B /scripts/depositarai.py "
        f'k3s-refresh "{site.config}" --record-scheduled-result\n'
    )
    result = report(capsys)
    assert result["method"] == "releases"
    assert result["refresh_root"] == str(site.root)
    assert result["refresh_config"] == str(site.config)
    assert result["next_refresh"] == "2026-01-04T19:30:00+00:00"
    assert result["entry"] == "closed" and result["summaries"] is True
    assert result["last_refresh"] == {
        "status": "failed",
        "ended_at": "2026-01-03T20:00:00+00:00",
    }
    assert cli.main(["site"]) == 0
    assert (
        "Follow the parts of the handbook for releases."
        in capsys.readouterr().out
    )


def test_site_names_the_file_that_led_it_to_the_cluster(
    site, capsys, monkeypatch, tmp_path
):
    kube = tmp_path / ".kube"
    kube.mkdir()
    monkeypatch.setenv("HOME", str(tmp_path))
    for name in ("depositarai", "config"):
        (kube / name).touch()
        monkeypatch.delenv("KUBECONFIG")
        site.kubeconfig = str(kube / name)
        assert report(capsys)["kubeconfig"] == site.kubeconfig
    assert cli.main(["site"]) == 0
    assert f"Kubeconfig {site.kubeconfig}\n" in capsys.readouterr().out
    site.extra = True
    assert cli.main(["site"]) == 1
    assert f"Kubeconfig {site.kubeconfig}\n" in capsys.readouterr().out
    # The name matters most when this cluster doesn't answer.
    site.denied = True
    result = report(capsys, code=1)
    assert result["kubeconfig"] == site.kubeconfig
    assert result["hint"].startswith("Cannot read the cluster.")


def test_two_sites_require_selection(site, capsys):
    site.extra = True
    result = report(capsys, code=1)
    assert {s["namespace"] for s in result["sites"]} == {"library", "archive"}
    assert report(capsys, str(site.config))["namespace"] == "library"
    assert report(capsys, "--namespace", "library")["release"] == "books"


def test_cluster_denied(site, capsys):
    site.denied = True
    result = report(capsys, code=1)
    # Either k3s doesn't run, or this account may not ask it.
    assert "sudo systemctl status k3s\n" in result["hint"]
    assert "sudo env" in result["hint"].splitlines()[-1]
    assert "commit" not in result


def test_a_shell_without_helm_needs_the_names_and_not_sudo(
    site, capsys, monkeypatch
):
    def run(args: list[str], **kwargs: object):
        if args[0] == "helm":
            raise FileNotFoundError(2, "No such file or directory", "helm")
        return site.run(args, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    hint = report(capsys, code=1)["hint"]
    assert "helm isn't on your PATH" in hint and "sudo" not in hint


def test_disabled_install_has_no_unit_or_history(site, capsys):
    site.enabled = False
    data = json.loads(site.config.read_bytes())
    del data["embedding"]
    site.write(site.config, data)
    result = report(capsys)
    assert result["timer"] == "off" and result["next_refresh"] is None
    assert result["last_refresh"] is None


@pytest.mark.parametrize(
    ("hourly", "state"), [(False, "off"), (True, "on"), (None, None)]
)
def test_site_reads_the_hourly_timer_separately(site, capsys, hourly, state):
    site.hourly = hourly
    result = report(capsys)
    assert result["timer"] == "on"
    assert result["visibility_timer"] == state
    assert cli.main(["site"]) == 0
    output = capsys.readouterr().out
    assert "Timer on" in output
    assert f"Hourly check {state or 'unknown'}" in output
    assert SECRET not in output


def test_timer_still_running_with_disabled_settings(site, capsys):
    data = json.loads(site.config.read_bytes())
    del data["embedding"]
    site.write(site.config, data)
    result = report(capsys)
    assert result["timer"] == "on"
    assert result["next_refresh"] == "2026-01-04T19:30:00+00:00"
    assert "settings turn the refresh off" in result["hint"]
    assert cli.main(["site"]) == 0
    output = capsys.readouterr().out
    assert "Timer on" in output and result["hint"] in output


def test_private_settings_need_the_refresh_account(site, capsys, monkeypatch):
    original = Path.open

    def deny(path: Path, *args: object, **kwargs: object):
        if path == site.config:
            raise PermissionError(SECRET)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", deny)
    result = report(capsys)
    assert result["refresh_root"] == str(site.root)
    assert result["catalog_day"] is None
    assert "sudo -Hu" in result["hint"]
    assert 'env "PATH=$PATH" python3 ' in result["hint"]


def test_wrong_site_does_not_supply_a_refresh(site, capsys):
    site.install = False
    data = json.loads(site.config.read_bytes())
    data["environment"]["SITE_NAMESPACE"] = "another"
    site.write(site.config, data)
    site.unit.write_text(
        "[Service]\nExecStart=/python -I -B /scripts/depositarai.py "
        f'k3s-refresh "{site.config}" --record-scheduled-result\n'
    )
    result = report(capsys)
    assert result["refresh_config"] is None
    assert result["last_refresh"] is None and result["catalog_day"] is None


def test_lease_is_unknown_without_an_agreed_path(site, capsys, monkeypatch):
    monkeypatch.delenv("SITE_LEASE")
    assert report(capsys)["site_lease"] is None
    usual = Path("/var/lib/depositarai-site.lock")
    is_file = Path.is_file
    for there in (True, False):
        monkeypatch.setattr(
            Path,
            "is_file",
            lambda path, there=there: (
                there if path == usual else is_file(path)
            ),
        )
        assert cli.main(["site"]) == 0
        out = capsys.readouterr().out
        assert ("Site lease unknown" in out) is not there
        assert (str(usual) in out) is there


@pytest.mark.parametrize("missing", ["kubectl", "helm"])
def test_site_names_a_program_that_the_shell_cannot_find(
    site, capsys, monkeypatch, missing
):
    run = site.run

    def absent(args, **kwargs):
        if args[0] == missing:
            raise FileNotFoundError(2, "No such file", missing)
        return run(args, **kwargs)

    monkeypatch.setattr(subprocess, "run", absent)
    hint = report(capsys, code=1)["hint"]
    assert hint.startswith(f"{missing} isn't on your PATH")
    assert "docs/guide/operations.md" in hint


def test_site_lists_each_pod_that_is_not_ready(site, capsys):
    ready = ("web", "web-nginx", "opensearch-search", "filtered-embedding")
    site.health.update(dict.fromkeys(ready, True))
    assert cli.main(["site"]) == 0
    assert "Not ready" not in capsys.readouterr().out
    site.health.update({"quota-redis": False, "session-redis": False})
    assert cli.main(["site"]) == 0
    out = capsys.readouterr().out
    assert "Site: reachable" in out
    assert "Not ready: quota-redis-0, session-redis-0\n" in out


def test_denied_pods_keep_the_route_and_explain_the_gap(site, capsys):
    site.deny_pods = True
    result = report(capsys)
    assert result["slot"] == "seed"
    assert result["commit"] is None and result["catalog_day"] is None
    assert 'sudo env "PATH=$PATH" KUBECONFIG=' in result["hint"]


def test_unverified_service_cannot_supply_a_date(site, capsys):
    site.write(
        site.root / record.STATE, {"active": site.seed, "service_uid": "old"}
    )
    assert report(capsys)["catalog_day"] is None


def test_config_cannot_select_a_different_site(site, capsys):
    site.extra = True
    result = report(capsys, "--namespace", "archive", str(site.config), code=1)
    assert "commit" not in result

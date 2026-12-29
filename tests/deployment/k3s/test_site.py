"""Exercise the operator command with the files and replies of a site."""

import json
import os
import pwd
import subprocess
from pathlib import Path

import pytest
import yaml

from depositarai import eligibility, private_io
from depositarai.operations import cli
from depositarai.operations.deployment import site as site_report
from depositarai.operations.deployment import storage
from depositarai.operations.deployment.refresh import (
    inspection,
    record,
    status,
)
from depositarai.operations.deployment.release import settings, units

COMMIT = "a" * 40
SLOT = "b" * 16
SECRET = "private-value"


class Site:
    def __init__(self, folder: Path):
        self.root = folder / "catalog"
        self.root.mkdir(mode=0o700)
        self.config = self.root / record.SETTINGS
        self.seed = {
            "slot": "seed",
            "catalog_day": "2026-01-02",
            "manifest": "c" * 64,
        }
        self.slot = "seed"
        self.annotations = {}
        self.install = True
        self.enabled = True
        self.hourly: bool | None = True
        self.denied = False
        self.deny_pods = False
        self.deny_switch = False
        self.switch_reads = 0
        self.switch = {"previous": "normal", "extra": SECRET}
        self.health = {"answer-model": True, "scope-model": True}
        self.model_env = {}
        self.literal = False
        self.extra = False
        self.kubeconfig = "/example/config"
        self.chart = yaml.safe_load(
            (settings.CHART / "Chart.yaml").read_bytes()
        )["name"]
        self.unit = folder / "user" / units.SERVICE
        self.unit.parent.mkdir()
        self.write(
            self.config,
            {
                "root": str(self.root),
                "seed": self.seed,
                "environment": {
                    "SITE_NAMESPACE": "library",
                    "DEPOSITAR_SITE": SECRET,
                },
                "api_key": SECRET,
                "embedding": {},
            },
        )
        self.write(
            status.STATUS_FILE,
            {
                "status": "failed",
                "ended_at": "2026-01-03T20:00:00Z",
                "reason": SECRET,
            },
        )

    def write(self, path: Path, data: dict):
        path.write_text(json.dumps(data))
        path.chmod(0o600)

    def run(self, args: list[str], **kwargs: object):
        tool, *words = args
        assert kwargs["env"]["KUBECONFIG"] == self.kubeconfig
        if tool == "systemctl":
            assert "show" in words
            enabled = self.enabled
            if "depositarai-k3s-visibility.timer" in words:
                enabled = self.hourly
                if enabled is None:
                    raise subprocess.CalledProcessError(1, args)
            fields = {
                "ActiveState": "active" if enabled else "inactive",
                "NextElapseUSecRealtime": "Sun 2026-01-04 19:30:00 UTC",
            }
            names = next(w for w in words if w.startswith("--property="))
            output = "".join(
                f"{key}={fields[key]}\n"
                for key in names.split("=")[1].split(",")
            )
            return subprocess.CompletedProcess(args, 0, output.encode())
        if self.denied or (self.deny_pods and "pods" in words):
            raise subprocess.CalledProcessError(
                1, args, stderr=SECRET.encode()
            )
        if tool == "helm":
            reply = self.helm(words)
        else:
            assert tool == "kubectl" and "get" in words
            reply = self.kube(words)
        return subprocess.CompletedProcess(args, 0, json.dumps(reply).encode())

    def helm(self, words: list[str]):
        if "list" in words:
            assert "--deployed" in words and "--failed" in words
            row = {
                "namespace": "library",
                "name": "books",
                "chart": self.chart + "-1.2.3",
                "status": "deployed",
            }
            rows = [row, {**row, "chart": "other-1.0.0", "name": "other"}]
            if self.extra:
                rows.append({**row, "namespace": "archive", "name": "papers"})
            return rows
        assert "books" in words and "library" in words
        if "status" in words:
            return {
                "info": {
                    "status": "deployed",
                    "last_deployed": "2026-01-01T02:00:00Z",
                }
            }
        assert "get" in words and "values" in words
        return {
            "sourceRevision": COMMIT,
            "storage": {"folder": str(self.root) if self.install else ""},
            "models": {
                "answer": {"api": "ollama"},
                "reranker": {"enabled": not self.install},
            },
            "publicEntry": {"enabled": not self.install},
            "inputs": {"entryMode": "switch"},
            "operator": {"email": SECRET},
        }

    def kube(self, words: list[str]):
        if "namespaces" in words:
            return {
                "items": [
                    {
                        "metadata": {
                            "name": "library",
                            "labels": {"depositarai-folder": "d" * 16},
                        }
                    }
                ]
                if self.install
                else []
            }
        if "service" in words:
            return {
                "metadata": {"uid": "route", "annotations": self.annotations},
                "spec": {
                    "selector": {
                        record.SLOT: self.slot,
                        "app.kubernetes.io/name": "site",
                        "app.kubernetes.io/component": record.API,
                    }
                },
            }
        if "pvc" in words:
            return {"spec": {"volumeName": words[words.index("pvc") + 1]}}
        if "pv" in words:
            claim = words[words.index("pv") + 1]
            return {
                "spec": {
                    "claimRef": {"namespace": "library", "name": claim},
                    "local": {"path": str(self.root / claim)},
                }
            }
        if "configmap" in words:
            self.switch_reads += 1
            if self.deny_switch:
                raise subprocess.CalledProcessError(1, words)
            return {"data": self.switch}
        assert "pods" in words and "app.kubernetes.io/name=site" in words
        env = {
            "SOURCE_REVISION": COMMIT,
            "SEARCH_API_MANIFEST_SHA256": "c" * 64
            if self.slot in ("first", "seed")
            else "e" * 64,
            "OTHER": SECRET,
            **self.model_env,
            "SEARCH_API_RERANK_ENABLED": str(int(not self.install)),
        }
        if self.literal:
            env["SEARCH_API_LITERAL_SEARCH"] = "1"
            env["SEARCH_API_RERANK_ENABLED"] = "0"
        pod = {
            "metadata": {
                "name": f"{record.API}-0",
                "labels": {
                    "app.kubernetes.io/name": "site",
                    "app.kubernetes.io/component": record.API,
                    record.SLOT: self.slot,
                },
            },
            "status": {
                "phase": "Running",
                "conditions": [{"type": "Ready", "status": "True"}],
            },
            "spec": {
                "containers": [
                    {
                        "name": record.API,
                        "env": [
                            {"name": k, "value": v} for k, v in env.items()
                        ],
                    }
                ]
            },
        }
        pods = [pod]
        for name, ready in self.health.items():
            labels = {
                "app.kubernetes.io/name": "site",
                "app.kubernetes.io/component": name,
            }
            condition = {"type": "Ready", "status": str(ready)}
            pods.append(
                {
                    "metadata": {"name": f"{name}-0", "labels": labels},
                    "status": {"conditions": [condition]},
                }
            )
        return {"items": pods}


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "check", lambda folder, **kw: "ok")
    monkeypatch.setattr(status, "STATUS_FILE", tmp_path / "last-run.json")
    monkeypatch.setenv("KUBECONFIG", "/example/config")
    monkeypatch.setenv("SITE_LEASE", "/example/lease")
    monkeypatch.delenv("REFRESH_ROOT", raising=False)
    fake = Site(tmp_path)
    monkeypatch.setattr(units, "user_unit_directory", lambda: fake.unit.parent)
    monkeypatch.setattr(subprocess, "run", fake.run)
    return fake


def report(capsys, *args: str, code: int = 0):
    result = cli.main(["site", *args, "--json"])
    assert result == code
    out, err = capsys.readouterr()
    assert SECRET not in out and not err
    return json.loads(out)


def test_losses_are_absent_before_the_catalog_is_compared():
    progress = status.Progress()
    assert "lost_entries" not in progress.details()


def test_site_shows_losses_without_copying_private_text(site, capsys):
    examples = [f"00000000-0000-4000-8000-{n:012d}" for n in range(3)]
    loss = {"count": 10, "shared": 1000, "examples": examples}
    status.record(
        {
            "status": "refreshed",
            "lost_entries": {
                "notes": {**loss, "detail": SECRET},
                SECRET: loss,
                "tags": {**loss, "examples": [SECRET, *examples[1:]]},
            },
        }
    )
    assert SECRET not in status.STATUS_FILE.read_text()
    last = report(capsys)["last_refresh"]
    assert last["lost_entries"] == {"notes": loss}
    assert cli.main(["site"]) == 0
    output = capsys.readouterr().out
    assert "notes" in output and "10/1000" in output
    assert all(key in output for key in examples)
    assert SECRET not in output


def test_losses_reject_invalid_counts_and_examples(site, capsys):
    ids = [f"00000000-0000-4000-8000-{n:012d}" for n in range(3)]
    loss = {"count": 10, "shared": 1000, "examples": ids}
    invalid = {
        "notes": {"count": 9},
        "publisher": {"count": "10"},
        "formats": {"shared": "1000"},
        "tags": {"count": 11, "shared": 10},
        "language": {"examples": dict.fromkeys(ids)},
        "time": {"examples": [*ids, ids[0]]},
        "place": {"examples": [*ids[:2], 1]},
        "process": {"examples": [*ids[:2], ids[2] + SECRET]},
    }
    status.record(
        {
            "status": "refreshed",
            "lost_entries": {
                key: {**loss, **fields} for key, fields in invalid.items()
            },
        }
    )
    assert "lost_entries" not in json.loads(status.STATUS_FILE.read_text())
    assert "lost_entries" not in report(capsys)["last_refresh"]


def test_site_reports_waiting_without_printing_ids(site, capsys, monkeypatch):
    key = "00000000-0000-4000-8000-000000000001"
    entries = {
        key: {"evidence": "private", "observed_at": "2026-01-01T00:00:00Z"}
    }
    data = {
        eligibility.FILE_NAME: eligibility.encode(1, entries).decode(),
        "visibility_waiting": '{"version":1,"positions":[0]}',
    }
    helm, kube = site.helm, site.kube

    def values(words):
        result = helm(words)
        if "values" in words:
            result["inputs"]["withdrawals"] = "withdrawals"
        return result

    monkeypatch.setattr(site, "helm", values)
    monkeypatch.setattr(
        site,
        "kube",
        lambda words: (
            {"data": data} if "withdrawals" in words else kube(words)
        ),
    )
    result = report(capsys)
    assert key not in json.dumps(result)
    assert result["withdrawals"]["waiting_for_refresh"] == 1
    assert cli.main(["site"]) == 0
    assert result["withdrawals"]["message"] in capsys.readouterr().out
    data[eligibility.FILE_NAME] = eligibility.encode(2, {}).decode()
    assert report(capsys)["withdrawals"]["waiting_for_refresh"] == 0


def test_site_shows_the_disk_check_without_healthchecks(
    site, capsys, monkeypatch
):
    def check(folder):
        assert folder == str(site.root)
        return "disk_index_blocks"

    monkeypatch.setattr(storage, "check", check)
    assert report(capsys)["disk"] == "disk_index_blocks"
    assert cli.main(["site"]) == 0
    assert "Disk  disk_index_blocks" in capsys.readouterr().out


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


def test_literal_search_has_no_summary_even_with_reranker_defaults(
    site, capsys, monkeypatch
):
    site.install = False
    original = site.helm

    def values(words):
        result = original(words)
        if "values" in words:
            del result["models"]["answer"]
        return result

    monkeypatch.setattr(site, "helm", values)
    site.literal = True
    site.health = {
        "web-nginx": True,
        "opensearch-search": True,
        "filtered-embedding": True,
        "reranker": True,
    }
    data = report(capsys)
    assert data["summaries"] is False
    assert data["health"]["literal_search"] is True
    assert data["health"]["reranker"] is False
    assert cli.main(["site"]) == 0
    out = capsys.readouterr().out
    assert "Search: words, meaning (literal search)" in out
    assert "Summary: off (models.answer: null)" in out


@pytest.mark.parametrize("stored_root", [True, False])
def test_refresh_settings_outside_the_site_folder(
    site, capsys, monkeypatch, stored_root
):
    site.chart = "depositarai-shadow" if stored_root else site.chart
    site.config = site.config.rename(site.root / "settings.json")
    site.unit.write_text(
        "[Service]\nExecStart=/python -I -B /scripts/depositarai.py "
        f'k3s-refresh "{site.config}" --scheduled\n'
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


def test_pending_route_is_not_the_last_recorded_active(site, capsys):
    site.slot = SLOT
    journal = site.root / record.STATE
    site.write(
        journal,
        {
            "service_uid": "route",
            "active": site.seed,
            "pending": {
                "slot": SLOT,
                "manifest": "e" * 64,
                "catalog_day": "2026-01-03",
            },
        },
    )
    before = journal.read_bytes()
    result = report(capsys)
    assert result["slot"] == SLOT and result["catalog_day"] == "2026-01-03"
    assert result["pending"] is True
    assert journal.read_bytes() == before
    site.slot = "seed"
    assert report(capsys)["catalog_day"] == "2026-01-02"


def test_site_distinguishes_a_running_night_from_an_interruption(site, capsys):
    site.write(
        site.root / record.STATE,
        {
            "active": site.seed,
            "service_uid": "route",
            "day": "2026-01-04",
            "scheduled_attempt": "a" * 32,
        },
    )
    site.write(
        status.STATUS_FILE,
        {"status": "refreshed", "ended_at": "2026-01-03T20:00:00Z"},
    )
    with private_io.locked_directory(site.root) as fd:
        assert report(capsys)["last_refresh"]["status"] == "interrupted"
        private_io.write_file(fd, status.ATTEMPT, b"a" * 32, max_bytes=32)
        with status.running(fd):
            assert report(capsys)["last_refresh"]["status"] == "in_progress"
    assert report(capsys)["last_refresh"] == {
        "status": "interrupted",
        "started_on": "2026-01-04",
    }
    assert cli.main(["site"]) == 0
    assert "Last refresh interrupted" in capsys.readouterr().out


def test_site_shows_the_slot_being_removed(site, capsys):
    site.write(
        site.root / record.STATE,
        {
            "service_uid": "route",
            "active": site.seed,
            "retiring": {"slot": SLOT, "bundle_path": SECRET},
        },
    )
    assert report(capsys)["retiring"] == SLOT
    assert cli.main(["site"]) == 0
    output = capsys.readouterr().out
    assert f"Removing catalog {SLOT}" in output
    assert SECRET not in output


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


@pytest.mark.parametrize("saved", [False, True])
def test_a_return_to_seed_needs_the_latest_record(site, capsys, saved):
    site.annotations[record.SWITCH] = "new"
    if saved:
        site.write(
            site.root / record.STATE,
            {
                "active": site.seed,
                "service_uid": "route",
                "catalog_switch": {"slot": "seed", "id": "old"},
            },
        )
    result = report(capsys)
    assert result["catalog_day"] is None
    assert "newest copy" in result["hint"]


def test_wrong_manifest_does_not_supply_a_date(site, capsys):
    data = json.loads(site.config.read_bytes())
    data["seed"]["manifest"] = "1" * 64
    site.write(site.config, data)
    result = report(capsys)
    assert result["catalog_day"] is None
    assert "refresh.json" in result["hint"]


def test_site_distinguishes_missing_settings_from_a_stale_journal(
    site, capsys
):
    site.slot = SLOT
    site.write(
        site.root / record.STATE,
        {
            "active": site.seed,
            "service_uid": "route",
            "retiring": {"slot": SLOT},
        },
    )
    result = report(capsys)
    assert result["slot"] == SLOT
    assert result["pending"] is None and not result.get("retiring")
    assert "refresh.json" in result["hint"]
    site.config.unlink()
    (site.root / record.STATE).unlink()
    site.root.rmdir()
    result = report(capsys)
    assert result["slot"] == SLOT
    assert "refresh-settings.json" in result["hint"]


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


@pytest.mark.parametrize("slot", ["first", "seed"])
def test_paused_retirement_reports_the_serving_copy(site, capsys, slot):
    site.slot = slot
    data = json.loads(site.config.read_bytes())
    data["seed"]["slot"] = slot
    site.write(site.config, data)
    site.write(
        status.STATUS_FILE,
        {
            "status": "paused",
            "reason": "refresh_recipe_changed",
            "ended_at": "2026-01-03T20:00:00Z",
        },
    )
    result = report(capsys)
    assert result["slot"] == slot
    assert result["catalog_day"] == "2026-01-02"
    assert result["pending"] is False
    assert result["last_refresh"]["reason"] == "refresh_recipe_changed"
    assert cli.main(["site"]) == 0
    assert "k3s-difference" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("reason", "expected"),
    [
        (
            "catalog_embedding_identity_changed",
            "catalog_embedding_identity_changed",
        ),
        ("refresh_count_anomaly", "refresh_count_anomaly"),
        ("refresh_baseline_missing", "refresh_baseline_missing"),
        (SECRET, None),
    ],
)
def test_site_only_shows_known_pause_reasons(site, capsys, reason, expected):
    site.write(
        status.STATUS_FILE,
        {
            "status": "paused",
            "reason": reason,
            "ended_at": "2026-01-03T20:00:00Z",
        },
    )
    result = report(capsys)
    assert result["last_refresh"].get("reason") == expected


@pytest.mark.parametrize(
    ("reason", "details", "advice"),
    [
        ("refresh_space", {"missing_bytes": 23}, "23 bytes more"),
        ("refresh_space", {"space_error": "index_size"}, "index size"),
        ("refresh_space", {}, "Check the catalog and index sizes"),
        ("k3s_refresh_slot_pending", {}, "interrupted refresh"),
        ("catalog_datasets_to_embed_limit", {}, "build a new index"),
        ("source_connection_failed", {}, "Check the source"),
    ],
)
def test_failed_refresh_shows_safe_advice(
    site, capsys, reason, details, advice
):
    status.record(
        {
            "status": "failed",
            "reason": "k3s_refresh_blocked",
            "error_code": reason,
            "next_step": SECRET,
            **details,
        }
    )
    saved = json.loads(status.STATUS_FILE.read_bytes())
    assert SECRET not in json.dumps(saved)
    site.write(
        status.STATUS_FILE,
        {
            **saved,
            "next_step": SECRET,
            "error_code": SECRET,
            "stage": "commit",
        },
    )
    last = report(capsys)["last_refresh"]
    assert last["reason"] == reason
    assert details.items() <= last.items()
    assert cli.main(["site"]) == 0
    out = capsys.readouterr().out
    assert SECRET not in out and reason in out and advice in out


@pytest.mark.parametrize("value", [True, 0, -1, 1.5, SECRET, [], {}])
def test_invalid_shortage_is_ignored(site, capsys, value):
    status.record(
        {"status": "failed", "reason": "refresh_space", "missing_bytes": value}
    )
    saved = json.loads(status.STATUS_FILE.read_bytes())
    assert "missing_bytes" not in saved
    site.write(
        status.STATUS_FILE,
        {**saved, "missing_bytes": value, "space_error": SECRET},
    )
    last = report(capsys)["last_refresh"]
    assert last["reason"] == "refresh_space"
    assert "missing_bytes" not in last
    assert "space_error" not in last


@pytest.mark.parametrize(
    ("mode", "denied", "expected"),
    [
        ("manual", False, "manual"),
        ("automatic", False, "automatic"),
        (None, False, "automatic"),
        (SECRET, False, None),
        ("manual", True, None),
    ],
)
def test_summary_mode_uses_the_entry_read(
    site, capsys, mode, denied, expected
):
    site.install = False
    site.health.update(reranker=True, **{"opensearch-search": True})
    site.deny_switch = denied
    if mode:
        site.switch["summary"] = mode
    data = report(capsys)
    assert data["summary_mode"] == expected
    assert data["entry"] == (None if denied else "closed")
    assert site.switch_reads == 1
    assert cli.main(["site"]) == 0
    out = capsys.readouterr().out
    assert SECRET not in out and site.switch_reads == 2
    line = out.split("Summary: ")[1].splitlines()[0]
    assert line.endswith(site_report.SUMMARY_MODES[expected or "unknown"])


def test_private_site_reads_summary_mode_too(site, capsys):
    site.switch["summary"] = "manual"
    data = report(capsys)
    assert data["entry"] == "private"
    assert data["summary_mode"] == "manual"
    assert site.switch_reads == 1


def test_status_uses_the_serving_pods_without_asking_models(site, capsys):
    site.install = False
    site.health = {
        "web": True,
        "web-nginx": True,
        "opensearch-search": True,
        "filtered-embedding": True,
        "reranker": False,
    }
    assert cli.main(["site"]) == 0
    out, err = capsys.readouterr()
    assert not err and SECRET not in out
    assert "Site: reachable" in out
    assert "Search: words, meaning" in out
    assert "Summary: off" in out and "models.reranker" in out


def test_an_unreadable_route_cannot_prove_a_search(site, capsys):
    site.deny_pods = True
    assert cli.main(["site"]) == 0
    out = capsys.readouterr().out
    assert "Site: Unknown" in out
    assert "Search: Unknown" in out
    assert "Summary: Unknown" in out


def test_unready_api_reports_only_the_fixed_embedding_error(
    site, capsys, monkeypatch
):
    run = site.run

    def unready(args, **kwargs):
        if "logs" in args:
            log = f"{SECRET}\nnot ready: catalog_embedding_mismatch\n"
            return subprocess.CompletedProcess(args, 0, log.encode())
        result = run(args, **kwargs)
        if "pods" in args:
            rows = json.loads(result.stdout)
            pod = rows["items"][0]
            pod["metadata"]["name"] = "api-1"
            pod["status"]["conditions"][0]["status"] = "False"
            result.stdout = json.dumps(rows).encode()
        return result

    monkeypatch.setattr(subprocess, "run", unready)
    data = report(capsys)
    assert data["health"]["api"] is False
    assert data["health"]["api_error"] == "catalog_embedding_mismatch"
    assert SECRET not in json.dumps(data)


def test_words_only_and_the_live_reranker_setting(site, capsys):
    site.health = {
        "web-nginx": True,
        "opensearch-search": True,
        "filtered-embedding": False,
        "reranker": True,
    }
    assert cli.main(["site"]) == 0
    out = capsys.readouterr().out
    assert "Search: words. Check filtered-embedding." in out
    assert "Summary: off (models.reranker.enabled=false)" in out


def test_unavailable_search_blocks_summary_even_with_reranker(site, capsys):
    site.install = False
    site.health = {
        "web-nginx": True,
        "opensearch-search": False,
        "reranker": True,
    }
    assert cli.main(["site"]) == 0
    out = capsys.readouterr().out
    assert "Search: unavailable" in out
    assert "Summary: unavailable (models.reranker.enabled=true)" in out


def test_ready_reranker_and_unknown_embedding(site, capsys):
    site.install = False
    site.health.update(reranker=True, **{"opensearch-search": True})
    assert cli.main(["site"]) == 0
    out = capsys.readouterr().out
    assert "Site: Unknown" in out
    assert "Search: words, meaning Unknown, reranker" in out
    assert "Summary: on (models.reranker.enabled=true)" in out


def test_site_reports_missing_catalog_download(site, capsys):
    ended = "2026-01-03T20:00:00+00:00"
    site.write(status.STATUS_FILE, {"status": "refreshed", "ended_at": ended})
    status.STATUS_FILE.with_name("download-failed").write_text(ended)
    assert report(capsys)["last_refresh"]["download_failed_since"] == ended
    assert cli.main(["site"]) == 0
    output = capsys.readouterr().out
    assert "Catalog download" in output
    assert ended in output


def test_site_reports_when_file_reading_stopped(site, capsys):
    since = "2026-01-01T20:00:00+00:00"
    site.write(
        status.STATUS_FILE,
        {
            "status": "unchanged",
            "reason": "files_reader_failed",
            "ended_at": "2026-01-03T20:00:00Z",
            "files_nights": 3,
            "files_since": since,
        },
    )
    assert report(capsys)["last_refresh"]["files_since"] == since
    assert cli.main(["site"]) == 0
    output = capsys.readouterr().out
    assert since in output
    assert "files_reader_failed" in output
    assert "files-of-new-datasets" in output


@pytest.mark.parametrize("web, expected", [(False, False), (None, None)])
def test_nginx_alone_cannot_serve_the_website(site, capsys, web, expected):
    site.health["web-nginx"] = True
    if web is not None:
        site.health["web"] = web
    assert report(capsys)["health"]["website"] is expected
    assert cli.main(["site"]) == 0
    out = capsys.readouterr().out
    assert "Site: reachable" not in out
    if web is False:
        assert "Check web." in out


@pytest.mark.parametrize("model", ["answer-model", "scope-model"])
def test_unready_model_is_named_for_its_task(site, capsys, model):
    site.install = False
    site.health.update(
        {"opensearch-search": True, "reranker": True, model: False}
    )
    assert cli.main(["site"]) == 0
    out = capsys.readouterr().out
    search, summary = out.split("Summary: ")
    summary = summary.splitlines()[0]
    assert model in search
    if model == "answer-model":
        assert model in summary
        assert "on (" not in summary
    else:
        assert model not in summary


def test_separate_summary_and_shared_scope(site, capsys):
    site.install = False
    site.health.update(
        {"opensearch-search": True, "reranker": True, "answer-model": False}
    )
    site.model_env = {
        "SEARCH_API_SCOPE_USE": "answer",
        "SEARCH_API_SUMMARY_ADDRESS": "https://example.org/v1",
    }
    assert cli.main(["site"]) == 0
    out = capsys.readouterr().out
    search, summary = out.split("Summary: ")
    summary = summary.splitlines()[0]
    assert "answer-model" in search
    assert "scope-model" not in search
    assert "answer-model" not in summary
    assert "Unknown" in summary

"""The command shows which catalog the site serves, and how the night ended."""

import json

import pytest

from depositarai import eligibility, private_io
from depositarai.operations import cli
from depositarai.operations.deployment import storage
from depositarai.operations.deployment.refresh import (
    record,
    status,
)

from .stand_in_site import SECRET, SLOT, report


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

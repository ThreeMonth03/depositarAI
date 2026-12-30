"""Check the scheduled refresh record from the CLI to the heartbeat code."""

import base64
import json
import os
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest

from depositarai.operations.catalog.errors import CatalogBuildError
from depositarai.operations.deployment.refresh import cluster
from depositarai.operations.deployment.refresh import export as refresh_export
from depositarai.operations.deployment.refresh import run as refresh
from depositarai.operations.deployment.refresh import status as refresh_status
from depositarai.operations.deployment.refresh.record import start_on

START = start_on(date(2026, 12, 21))
RUN = timedelta(minutes=70)
DAY = timedelta(days=1)
DUPLICATE = {"status": "skipped", "reason": "already_started"}


class Site:
    """Run scheduled refreshes and heartbeat checks at chosen times."""

    def __init__(self, root, monkeypatch):
        self.status_file = root / "status/last-run.json"
        self.status_file.parent.mkdir()
        self.config = root / "refresh.json"
        self.config.write_text("{}", encoding="utf-8")
        self.monkeypatch = monkeypatch
        monkeypatch.setattr(refresh_status, "STATUS_FILE", self.status_file)

    def set_time(self, now):
        class Clock(datetime):
            @staticmethod
            def now(_):
                return now

        self.monkeypatch.setattr(refresh_status, "datetime", Clock)

    def refresh(
        self,
        result,
        *,
        night=0,
        length=RUN,
        options=("--record-scheduled-result",),
    ):
        def run(*_args, **_options):
            if isinstance(result, Exception):
                raise result
            return dict(result)

        self.set_time(START + night * DAY + length)
        self.monkeypatch.setattr(refresh, "run", run)
        # These results name no catalog that could be written.
        self.monkeypatch.setattr(
            refresh_export, "write", lambda *_, **kw: None
        )
        return refresh.main([str(self.config), *options])

    def check(self, *, night=0, minutes=150):
        self.set_time(START + night * DAY + timedelta(minutes=minutes))
        return refresh_status.check()


@pytest.fixture
def site(tmp_path, monkeypatch):
    return Site(tmp_path, monkeypatch)


@pytest.mark.parametrize(
    "flag", ["--record-scheduled-result", "--resume", "--use-previous"]
)
def test_missing_settings_are_named_before_recovery(site, capsys, flag):
    site.config.unlink()
    assert refresh.main([str(site.config), flag]) == 1
    output = capsys.readouterr()
    result = json.loads(output.out)
    assert "refresh-settings.json" in result["next_step"]
    assert "rollback" not in output.err
    if flag == "--record-scheduled-result":
        saved = json.loads(site.status_file.read_bytes())
        assert saved["next_step"] == result["next_step"]
    else:
        assert result["next_step"] in output.err


@pytest.mark.parametrize(
    ("result", "exit_code", "code"),
    [
        ({"status": "refreshed"}, 0, "ok"),
        ({"status": "unchanged"}, 0, "ok"),
        ({"status": "paused"}, 1, "refresh_failed"),
        (ValueError("blocked"), 1, "refresh_failed"),
        (BlockingIOError(), 1, "refresh_failed"),
        # A timer that fires at another hour ends here.
        (
            {"status": "skipped", "reason": "outside_start_window"},
            1,
            "refresh_failed",
        ),
    ],
)
def test_scheduled_outcome_reaches_the_check(site, result, exit_code, code):
    assert site.refresh(result) == exit_code
    assert site.check() == code


@pytest.mark.parametrize("options", [(), ("--rollback",)])
def test_manual_runs_do_not_change_the_record(site, options):
    site.refresh(ValueError("blocked"))
    site.refresh({"status": "refreshed"}, options=options)
    assert site.check() == "refresh_failed"


@pytest.mark.parametrize(
    "code",
    ["catalog_datasets_to_embed_limit", "catalog_shadow_cache_miss_limit"],
)
def test_the_alert_says_when_the_index_needs_rebuilding(site, code):
    assert site.refresh(CatalogBuildError(code)) == 1
    record = json.loads(site.status_file.read_bytes())
    assert record["reason"] == code
    assert "build a new index" in record["next_step"]
    assert site.check() == "refresh_failed"


@pytest.mark.parametrize("reason", ["prepare_deadline", "scheduler_capacity"])
def test_scheduled_reason_survives_without_advice(site, reason):
    site.refresh({"status": "deferred", "reason": reason})
    public = json.loads(site.status_file.read_bytes())
    assert public["reason"] == reason
    assert "next_step" not in public


def test_public_record_discards_untrusted_diagnostics(site):
    site.refresh(
        {
            "status": "failed",
            "reason": "private",
            "error_code": "private",
            "next_step": "private",
        }
    )
    assert "private" not in site.status_file.read_text()
    assert "reason" not in refresh_status.last_refresh()


@pytest.mark.parametrize("code", ["blocked", "scheduler_capacity_unavailable"])
def test_refusals_are_readable_as_failures(site, code):
    refresh_status.record({"status": code, "exception": "private"})
    saved = json.loads(site.status_file.read_bytes())
    assert saved["status"] == "failed" and saved["reason"] == code
    assert "private" not in json.dumps(saved)
    for status in ("failed", code):
        site.status_file.write_text(json.dumps({**saved, "status": status}))
        last = refresh_status.last_refresh()
        assert last["status"] == "failed" and last["reason"] == code


def test_previous_timer_still_records_a_result(site):
    site.refresh(ValueError("blocked"), options=("--scheduled",))
    assert site.check() == "refresh_failed"


def test_missing_run_alerts_after_the_next_window(site):
    # A disabled or stopped timer and a killed run all leave no new record.
    site.refresh({"status": "refreshed"})
    assert site.check(night=1, minutes=78) == "ok"
    assert site.check(night=1, minutes=191) == "refresh_overdue"
    site.refresh({"status": "refreshed"}, night=2)
    assert site.check(night=2) == "ok"


@pytest.mark.parametrize(
    "content",
    [
        None,
        b"",
        b"{",
        b"[]",
        b'{"status":"refreshed"}',
        b'{"status":[],"ended_at":"2026-12-21T20:40:00+00:00"}',
        b'{"status":"refreshed","ended_at":"2026-12-21T20:40:00"}',
        b'{"status":"refreshed","ended_at":"2026-12-22T20:40:00+00:00"}',
    ],
    ids=[
        "missing",
        "empty",
        "truncated",
        "not-an-object",
        "no-time",
        "bad-status",
        "no-time-zone",
        "future",
    ],
)
def test_unusable_record_alerts_until_the_next_success(site, content):
    if content is not None:
        site.status_file.write_bytes(content)
    assert site.check() == "refresh_unavailable"
    site.refresh({"status": "refreshed"}, night=1)
    assert site.check(night=1) == "ok"


def test_unreadable_record_alerts(site):
    site.status_file.mkdir()
    assert site.check() == "refresh_unavailable"


def test_download_marker_without_a_zone_cannot_report_a_healthy_site(site):
    site.refresh({"status": "refreshed"})
    marker = site.status_file.with_name("download-failed")
    marker.write_text("2026-01-01T20:00:00")
    assert site.check() == "refresh_unavailable"


def test_preflight_reads_only_the_scheduled_status_and_times(site):
    site.refresh({"status": "refreshed"})
    record = json.loads(site.status_file.read_bytes())
    site.status_file.write_text(json.dumps({**record, "reason": "private"}))
    assert refresh_status.last_refresh() == record
    for field in ("ended_at", "status"):
        site.status_file.write_text(json.dumps({**record, field: "private"}))
        assert refresh_status.last_refresh() is None


def test_unknown_status_counts_as_a_failure(site):
    site.refresh({"status": "something_new"})
    assert site.check() == "refresh_failed"


def test_record_is_readable_by_other_accounts_and_holds_no_details(site):
    site.refresh(
        {"status": "refreshed", "bundle_id": "private", "reason": None}
    )
    assert site.status_file.stat().st_mode & 0o777 == 0o644
    assert json.loads(site.status_file.read_bytes()) == {
        "status": "refreshed",
        "ended_at": (START + RUN).isoformat(),
        "last_success_at": (START + RUN).isoformat(),
    }
    assert list(site.status_file.parent.iterdir()) == [site.status_file]


def test_refusal_and_result_belong_to_different_attempts(site):
    site.set_time(START)
    journal = {
        "day": START.date().isoformat(),
        "scheduled_attempt": "a" * 32,
    }
    refresh_status.record({"status": "failed"}, attempt="b" * 32)
    assert refresh_status.last_refresh(journal)["status"] == "interrupted"
    refresh_status.record({"status": "unchanged"}, attempt="a" * 32)
    before = site.status_file.read_bytes()
    site.refresh(BlockingIOError())
    assert site.status_file.read_bytes() == before
    assert site.status_file.with_name("last-refusal.json").exists()
    assert refresh_status.last_refresh(journal)["status"] == "unchanged"
    assert site.check() == "ok"


@pytest.mark.parametrize(
    "bad",
    [
        *(b"{", b"[]", b'{"ended_at":null}'),
        b'{"ended_at":"2026-12-25T20:40:00+00:00"}',
    ],
)
def test_a_good_night_ends_the_alarm_of_a_damaged_refusal(site, bad):
    result = {
        "status": "unchanged",
        "kubeconfig": {"code": "ok", "days_left": 40},
    }
    site.refresh(result)
    refusal = site.status_file.with_name("last-refusal.json")
    refusal.write_bytes(bad)
    os.utime(site.status_file, (1, 1))
    os.utime(refusal, (2, 2))
    assert site.check() == "refresh_unavailable"
    site.refresh(result, night=1)
    assert site.check(night=1) == "ok"
    assert refresh_status.check_certificate() == "ok"
    assert refresh_status.last_refresh()["status"] == "unchanged"


def test_a_later_refusal_supersedes_an_interrupted_night(site):
    journal = {
        "day": START.date().isoformat(),
        "scheduled_day": START.date().isoformat(),
        "scheduled_attempt": "a" * 32,
    }
    site.refresh(BlockingIOError())
    assert refresh_status.last_refresh(journal)["status"] == "interrupted"
    site.refresh(BlockingIOError(), night=1)
    assert site.check(night=1) == "refresh_failed"
    last = refresh_status.last_refresh(journal)
    assert last["status"] == "failed"
    assert last["reason"] == "product_operation_busy"


def test_duplicate_start_keeps_a_failure_from_the_same_night(site):
    site.refresh({"status": "refreshed"})
    site.refresh(ValueError("blocked"), night=1)
    assert site.refresh(DUPLICATE, night=1) == 0
    assert site.check(night=1) == "refresh_failed"


@pytest.mark.parametrize(
    ("ended", "reason", "expected"),
    [
        (None, None, "interrupted"),
        ("2026-12-20T23:00:00Z", None, "interrupted"),
        ("2026-12-22T01:00:00+08:00", "already_started", "interrupted"),
        ("2026-12-21T19:00:00Z", None, "unchanged"),
        ("2026-12-22T00:00:00Z", "already_started", "skipped"),
    ],
)
def test_journal_without_attempt_id_needs_a_finish_on_its_day(
    site, ended, reason, expected
):
    # An older journal names the day but has no attempt ID.
    record = {"status": "skipped" if reason else "unchanged"}
    if ended:
        record["ended_at"] = ended
    if reason:
        record["reason"] = reason
    site.status_file.write_text(json.dumps(record))
    last = refresh_status.last_refresh({"day": "2026-12-21"})
    assert last["status"] == expected


@pytest.mark.parametrize(
    "reason",
    ["reader_failed", "reader_not_started", "source_refused", "step_failed"],
)
def test_third_actionable_night_alerts_until_recovery(site, reason):
    def stopped(why):
        return {"status": "unchanged", "files": {"stopped_by": why}}

    site.refresh(stopped("reader_failed"))
    site.refresh(stopped("step_failed"), night=1)
    site.refresh(DUPLICATE, night=1)
    assert site.check(night=1) == "ok"
    site.refresh(stopped(reason), night=2)
    assert site.check(night=2) == f"files_{reason}"
    last = refresh_status.last_refresh()
    assert last["files_since"] == (START + RUN).isoformat()
    assert last["files_nights"] == 3
    site.refresh({"status": "refreshed", "files": {"read": 1}}, night=3)
    assert site.check(night=3) == "ok"
    site.refresh(stopped(reason), night=4)
    assert site.check(night=4) == "ok"
    assert refresh_status.last_refresh()["files_nights"] == 1


@pytest.mark.parametrize("files", [{"failed": 1}, {"stopped_by": "time_up"}])
def test_an_ordinary_file_failure_breaks_the_streak(site, files):
    stopped = {"status": "unchanged", "files": {"stopped_by": "reader_failed"}}
    site.refresh(stopped)
    site.refresh(stopped, night=1)
    site.refresh({"status": "unchanged", "files": files}, night=2)
    site.refresh(stopped, night=3)
    assert site.check(night=3) == "ok"
    assert refresh_status.last_refresh()["files_nights"] == 1


def test_a_skipped_night_breaks_the_streak(site):
    stopped = {"status": "unchanged", "files": {"stopped_by": "reader_failed"}}
    site.refresh(stopped)
    site.refresh(stopped, night=2)
    assert refresh_status.last_refresh()["files_nights"] == 1


@pytest.mark.parametrize("quiet", [{"status": "deferred"}, DUPLICATE])
def test_second_quiet_night_in_a_row_alerts(site, quiet):
    site.refresh({"status": "refreshed"})
    assert site.refresh(quiet, night=1) == 0
    assert site.check(night=1) == "ok"
    site.refresh(quiet, night=2)
    assert site.check(night=2, minutes=210) == "refresh_stale"
    site.refresh({"status": "unchanged"}, night=3)
    assert site.check(night=3) == "ok"


def test_longest_gaps_between_healthy_runs_stay_quiet(site):
    site.refresh({"status": "unchanged"}, length=timedelta(minutes=1))
    assert site.check(night=1, minutes=78) == "ok"
    site.refresh({"status": "deferred"}, night=1)
    assert site.check(night=2, minutes=78) == "ok"


def test_failed_night_does_not_count_as_a_success(site):
    site.refresh({"status": "refreshed"})
    site.refresh(ValueError("blocked"), night=1)
    site.refresh({"status": "deferred"}, night=2)
    assert site.check(night=2, minutes=210) == "refresh_stale"


@pytest.mark.parametrize("saved_status", ["refreshed", "deferred"])
def test_missing_success_time_alerts_until_a_refresh_succeeds(
    site, saved_status
):
    ended = (START + RUN).isoformat()
    record = {"status": saved_status, "ended_at": ended}
    site.status_file.write_text(json.dumps(record), encoding="utf-8")
    assert site.check() == "refresh_stale"
    site.refresh({"status": "deferred"}, night=1)
    assert site.check(night=1) == "refresh_stale"
    site.refresh({"status": "refreshed"}, night=2)
    assert site.check(night=2) == "ok"
    site.refresh({"status": "deferred"}, night=3)
    assert site.check(night=3) == "ok"


@pytest.mark.parametrize(
    ("credential", "code"),
    [
        ({"code": "refresh_token_no_expiry"}, "refresh_token_expiry_unknown"),
        (
            {"code": "refresh_token_expiry_unknown"},
            "refresh_token_expiry_unknown",
        ),
        ({"code": "ok", "days_left": 31}, "ok"),
        (
            {"code": "refresh_certificate_expiring", "days_left": 30},
            "refresh_certificate_expiring",
        ),
        ({"code": "private"}, "refresh_certificate_unavailable"),
        (
            {"code": "ok", "days_left": "private"},
            "refresh_certificate_unavailable",
        ),
    ],
)
def test_only_safe_credential_details_reach_the_heartbeat(
    site, credential, code
):
    result = {
        "status": "unchanged",
        "kubeconfig": {**credential, "key": "private"},
    }
    assert site.refresh(result) == 0
    assert "private" not in site.status_file.read_text()
    assert site.check() == "ok"
    assert refresh_status.check_certificate() == code
    assert site.check(night=1, minutes=191) == "refresh_overdue"
    assert refresh_status.check_certificate() == refresh_status.UNAVAILABLE
    assert site.check(night=45) == "refresh_overdue"
    assert refresh_status.check_certificate() == refresh_status.UNAVAILABLE
    assert site.refresh({**result, "status": "failed"}, night=1) == 1
    assert site.check(night=1) == "refresh_failed"
    assert refresh_status.check_certificate() == code


@pytest.mark.parametrize(
    ("days", "code"),
    [
        (31, "ok"),
        (30, "refresh_token_expiring"),
        (-1, "refresh_token_expiring"),
        (None, "refresh_token_expiry_unknown"),
        (True, "refresh_token_expiry_unknown"),
        ("private", "refresh_token_expiry_unknown"),
    ],
)
@pytest.mark.parametrize("external", [False, True, 0o640, 0o644])
def test_token_expiry_reaches_the_heartbeat(site, days, code, external):
    now = START + RUN
    site.set_time(now)
    site.monkeypatch.setattr(cluster, "datetime", refresh_status.datetime)
    claims = {"sub": "private"}
    if type(days) is int:
        claims["exp"] = int((now + days * DAY).timestamp())
    elif days is not None:
        claims["exp"] = days
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(
        b"="
    )
    token = b"e30." + payload + b".c2ln"
    view = b"token:" + token
    if external:
        path = site.config.with_name("private")
        path.write_bytes(token + b"\n")
        path.chmod(0o600 if external is True else external)
        view = b"tokenFile:private"
    site.monkeypatch.setattr(
        cluster.subprocess,
        "run",
        lambda *_args, **_kw: SimpleNamespace(stdout=view),
    )
    result = cluster.inspect_kubeconfig({"kubeconfig": str(site.config)})
    if external in (0o640, 0o644) and code != "refresh_token_expiring":
        code = "refresh_token_unsafe_mode"
    expected = {"code": code}
    if type(days) is int:
        expected["days_left"] = max(days, 0)
    assert result == expected
    assert site.refresh({"status": "unchanged", "kubeconfig": result}) == 0
    assert "private" not in site.status_file.read_text()
    assert refresh_status.check_certificate() == code


@pytest.mark.parametrize("value", [5, "soon", "2027-01-01T00:00:00+00:00"])
def test_bad_success_time_alerts_until_one_succeeds(site, value):
    site.refresh({"status": "refreshed"})
    record = json.loads(site.status_file.read_bytes())
    record["last_success_at"] = value
    site.status_file.write_text(json.dumps(record), encoding="utf-8")
    assert site.check() == "refresh_unavailable"
    site.refresh({"status": "deferred"}, night=1)
    assert site.check(night=1) != "ok"
    site.refresh({"status": "refreshed"}, night=2)
    assert site.check(night=2) == "ok"


def test_quiet_night_keeps_only_the_previous_success_time(site):
    record = {"last_success_at": "private text"}
    site.status_file.write_text(json.dumps(record), encoding="utf-8")
    site.refresh({"status": "deferred"})
    assert "private text" not in site.status_file.read_text(encoding="utf-8")


def test_failed_write_keeps_the_refresh_result_and_still_alerts(site, capsys):
    site.status_file.parent.rmdir()
    assert site.refresh({"status": "refreshed"}) == 0
    output = capsys.readouterr()
    assert json.loads(output.out)["status"] == "refreshed"
    assert output.err == "k3s_refresh_status_write_failed FileNotFoundError\n"
    assert site.check() == "refresh_unavailable"

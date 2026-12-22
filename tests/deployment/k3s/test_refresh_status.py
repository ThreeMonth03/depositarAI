"""Check the scheduled refresh record from the CLI to the heartbeat code."""

import json
from datetime import datetime, timedelta, timezone

import pytest

from search.operations.deployment import k3s_refresh, k3s_refresh_status

pytestmark = pytest.mark.unit

START = datetime(2026, 12, 21, 19, 30, tzinfo=timezone.utc)
RUN = timedelta(minutes=70)
DAY = timedelta(days=1)


class Site:
    """Run scheduled refreshes and heartbeat checks at chosen times."""

    def __init__(self, root, monkeypatch):
        self.status_file = root / "status/last-run.json"
        self.status_file.parent.mkdir()
        self.config = root / "refresh.json"
        self.config.write_text("{}", encoding="utf-8")
        self.monkeypatch = monkeypatch
        monkeypatch.setattr(
            k3s_refresh_status, "STATUS_FILE", self.status_file
        )

    def set_time(self, now):
        class Clock(datetime):
            @staticmethod
            def now(_):
                return now

        self.monkeypatch.setattr(k3s_refresh_status, "datetime", Clock)

    def refresh(self, result, *, night=0, options=("--scheduled",)):
        def run(*_args, **_options):
            if isinstance(result, Exception):
                raise result
            return dict(result)

        self.set_time(START + night * DAY + RUN)
        self.monkeypatch.setattr(k3s_refresh, "run", run)
        return k3s_refresh.main([str(self.config), *options])

    def check(self, *, night=0, hour=22, minute=0):
        day = START + night * DAY
        self.set_time(day.replace(hour=hour, minute=minute))
        return k3s_refresh_status.check()


@pytest.fixture
def site(tmp_path, monkeypatch):
    return Site(tmp_path, monkeypatch)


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


def test_missing_run_alerts_after_the_next_window(site):
    # A disabled or stopped timer and a killed run all leave no new record.
    site.refresh({"status": "refreshed"})
    assert site.check(night=1, hour=20, minute=48) == "ok"
    assert site.check(night=1, hour=22, minute=41) == "refresh_overdue"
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


def test_unknown_status_counts_as_a_failure(site):
    site.refresh({"status": "something_new"})
    assert site.check() == "refresh_failed"


def test_record_is_readable_by_other_accounts_and_holds_no_details(site):
    site.refresh({"status": "refreshed", "bundle_id": "private"})
    assert site.status_file.stat().st_mode & 0o777 == 0o644
    assert json.loads(site.status_file.read_bytes()) == {
        "status": "refreshed",
        "ended_at": (START + RUN).isoformat(),
    }
    assert list(site.status_file.parent.iterdir()) == [site.status_file]


def test_duplicate_start_keeps_a_failure_from_the_same_night(site):
    duplicate = {"status": "skipped", "reason": "already_started"}
    site.refresh(ValueError("blocked"))
    assert site.refresh(duplicate) == 0
    assert site.check() == "refresh_failed"
    site.refresh(duplicate, night=1)
    assert site.check(night=1) == "ok"


def test_failed_write_keeps_the_refresh_result_and_still_alerts(site, capsys):
    site.status_file.parent.rmdir()
    assert site.refresh({"status": "refreshed"}) == 0
    output = capsys.readouterr()
    assert json.loads(output.out)["status"] == "refreshed"
    assert output.err == "k3s_refresh_status_write_failed FileNotFoundError\n"
    assert site.check() == "refresh_unavailable"

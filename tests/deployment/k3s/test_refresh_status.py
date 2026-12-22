"""Exercise the scheduled CLI's record and the heartbeat's real reader."""

import json
import runpy
import subprocess
import sys
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from search.operations.deployment import k3s_refresh, k3s_refresh_status
from search.operations.heartbeat import operator, settings
from search.operations.shared import refresh_status
from search.operations.shared.paths import repository_root

pytestmark = pytest.mark.unit

STARTED = datetime.fromisoformat("2026-12-21T19:30:00+00:00")
ENDED = STARTED + timedelta(minutes=70)
ELAPSE = "Mon 2026-12-21 19:30:00 UTC"


@pytest.fixture
def status_path(tmp_path, monkeypatch):
    tmp_path.chmod(refresh_status.DIRECTORY_MODE)
    path = tmp_path / "last-run.json"
    monkeypatch.setattr(refresh_status, "PATH", path)
    return path


@pytest.fixture
def timer(monkeypatch):
    values = {
        "ActiveState": "active",
        "SubState": "running",
        "UnitFileState": "enabled",
        "TimersCalendar": (
            f"{{ OnCalendar=*-*-* 19:30:00 UTC ; next_elapse={ELAPSE} }}"
        ),
        "NextElapseUSecRealtime": ELAPSE,
    }
    monkeypatch.setattr(
        k3s_refresh_status.k3s_release_units, "show", lambda *_: values
    )
    return values


@pytest.mark.usefixtures("timer")
@pytest.mark.parametrize(
    ("result", "outcome", "exit_code", "code"),
    [
        ({"status": "refreshed"}, "refreshed", 0, "ok"),
        ({"status": "deferred"}, "deferred", 0, "ok"),
        ({"status": "skipped"}, "skipped", 0, "ok"),
        ({"status": "paused"}, "failed", 1, "refresh_failed"),
        (ValueError("blocked"), "failed", 1, "refresh_failed"),
        (BlockingIOError(), "lock_busy", 1, "refresh_lock_busy"),
        (
            {"status": "skipped", "reason": "outside_start_window"},
            "late",
            1,
            "refresh_late",
        ),
    ],
)
def test_scheduled_cli_writes_record(
    status_path, monkeypatch, result, outcome, exit_code, code
):
    config = status_path.parent / "config.json"
    config.write_text("{}", encoding="utf-8")
    times = iter([STARTED, ENDED, STARTED, ENDED])

    class Clock(datetime):
        @staticmethod
        def now(_):
            return next(times)

    def run(*_args, **_options):
        if isinstance(result, Exception):
            raise result
        return result.copy()

    monkeypatch.setattr(k3s_refresh_status, "datetime", Clock)
    monkeypatch.setattr(k3s_refresh, "run", run)
    for _ in range(2):
        assert k3s_refresh.main([str(config), "--scheduled"]) == exit_code
        assert refresh_status.check(status_path, now=ENDED) == code
    assert status_path.stat().st_mode & 0o777 == 0o640
    assert status_path.stat().st_gid == status_path.parent.stat().st_gid
    record = json.loads(status_path.read_bytes())
    assert record["outcome"] == outcome
    assert record["revision"] is not None and len(record["revision"]) == 40
    assert record["started_at"] == STARTED.isoformat()
    assert record["ended_at"] == ENDED.isoformat()
    assert record["next_elapse"] == STARTED.isoformat()
    assert set(status_path.parent.iterdir()) == {status_path, config}


@pytest.mark.parametrize("problem", ["disabled", "stopped", "wrong_elapse"])
def test_timer_alert(status_path, timer, problem):
    if problem == "disabled":
        timer["UnitFileState"] = "disabled"
    elif problem == "stopped":
        timer["ActiveState"] = "inactive"
    else:
        timer["NextElapseUSecRealtime"] = "Tue 2026-12-22 20:10:00 UTC"
    k3s_refresh_status.write("unchanged", STARTED, ENDED)
    assert refresh_status.check(status_path, now=ENDED) == "refresh_timer"


@pytest.mark.usefixtures("timer")
def test_does_not_alert_during_the_next_run_then_alerts_when_missing(
    status_path,
):
    k3s_refresh_status.write("refreshed", STARTED, ENDED)
    deadline = STARTED + timedelta(days=1, minutes=78)
    assert (
        refresh_status.check(status_path, now=deadline - timedelta(seconds=1))
        == "ok"
    )
    assert refresh_status.check(status_path, now=deadline) == "refresh_timer"
    assert (
        refresh_status.check(
            status_path, now=STARTED + timedelta(hours=26, seconds=1)
        )
        == "refresh_stale"
    )


@pytest.mark.parametrize(
    "problem", ["missing", "unreadable", "malformed", "wrong_time"]
)
def test_status_unavailable(status_path, problem):
    if problem != "missing":
        value = (
            '{"started_at":"2026-12-21T19:30:00"}'
            if problem == "wrong_time"
            else "{"
        )
        status_path.write_text(value, encoding="utf-8")
        status_path.chmod(0 if problem == "unreadable" else 0o640)
    assert (
        refresh_status.check(status_path, now=ENDED) == "refresh_unavailable"
    )


@pytest.mark.usefixtures("timer")
@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("revision", "z" * 40),
        ("revision", "a" * 39),
        ("unknown", True),
        ("started_at", "2026-12-21T19:30:00"),
        ("outcome", "unknown"),
    ],
)
def test_reader_rejects_bad_record_fields(status_path, field, value):
    k3s_refresh_status.write("refreshed", STARTED, ENDED)
    record = json.loads(status_path.read_bytes())
    record[field] = value
    status_path.write_text(json.dumps(record), encoding="utf-8")
    assert (
        refresh_status.check(status_path, now=ENDED) == "refresh_unavailable"
    )


@pytest.mark.parametrize(
    ("service_result", "start_known"),
    [("timeout", True), ("exit-code", False)],
)
def test_stop_hook_records_failure(
    status_path, timer, monkeypatch, service_result, start_known
):
    monkeypatch.setenv("SERVICE_RESULT", "success")
    assert k3s_refresh.main(["unused.json", "--record-interruption"]) == 0
    assert not status_path.exists()
    monkeypatch.setenv("SERVICE_RESULT", service_result)
    timer["ExecMainStartTimestamp"] = ELAPSE if start_known else ""
    script = repository_root() / "scripts/k3s_refresh.py"
    monkeypatch.setattr(sys, "argv", [str(script), "--help"])
    with pytest.raises(SystemExit, match="^0$"):
        runpy.run_path(str(script), run_name="__main__")
    monkeypatch.setitem(sys.modules, k3s_refresh.__name__, None)
    monkeypatch.setattr(
        sys, "argv", [str(script), "unused.json", "--record-interruption"]
    )
    with pytest.raises(SystemExit) as exited:
        runpy.run_path(str(script), run_name="__main__")
    assert exited.value.code == 0
    record = json.loads(status_path.read_bytes())
    ended = datetime.fromisoformat(record["ended_at"])
    assert refresh_status.check(status_path, now=ended) == "refresh_failed"
    assert (
        record["started_at"] == (STARTED if start_known else ended).isoformat()
    )


@pytest.mark.parametrize("outcome", ["refreshed", "late", "lock_busy"])
def test_stop_hook_keeps_record_from_same_invocation(
    status_path, timer, monkeypatch, outcome
):
    timer["ExecMainStartTimestamp"] = ELAPSE
    monkeypatch.setenv("INVOCATION_ID", "a" * 32)
    k3s_refresh_status.write(outcome, STARTED, ENDED)
    original = status_path.read_bytes()
    monkeypatch.setenv("SERVICE_RESULT", "exit-code")
    assert k3s_refresh.main(["unused.json", "--record-interruption"]) == 0
    assert status_path.read_bytes() == original
    monkeypatch.setenv("INVOCATION_ID", "b" * 32)
    assert k3s_refresh.main(["unused.json", "--record-interruption"]) == 0
    assert json.loads(status_path.read_bytes())["outcome"] == "failed"


@pytest.mark.usefixtures("timer")
@pytest.mark.parametrize(
    ("outcome", "day_offset", "preserved"),
    [
        ("failed", 0, True),
        ("late", 0, True),
        ("lock_busy", 0, True),
        ("refreshed", 0, False),
        ("failed", 1, False),
    ],
)
def test_already_started_keeps_only_same_day_failures(
    status_path, outcome, day_offset, preserved
):
    offset = timedelta(days=day_offset)
    k3s_refresh_status.write(outcome, STARTED - offset, ENDED - offset)
    original = status_path.read_bytes()
    result = {"status": "skipped", "reason": "already_started"}
    assert k3s_refresh_status._scheduled_result(result, 0, STARTED) == 0
    if preserved:
        assert status_path.read_bytes() == original
    else:
        assert json.loads(status_path.read_bytes())["outcome"] == "skipped"


@pytest.mark.usefixtures("timer")
@pytest.mark.parametrize(
    "git_failure", [OSError(), subprocess.CompletedProcess([], 1, "")]
)
def test_unavailable_revision_and_invalid_outcome(
    status_path, monkeypatch, git_failure
):
    def git(*_args, **_kwargs):
        if isinstance(git_failure, OSError):
            raise git_failure
        return git_failure

    monkeypatch.setattr(
        k3s_refresh_status.source_identity, "run_captured_command", git
    )
    k3s_refresh_status.write("unknown", STARTED, ENDED)
    assert json.loads(status_path.read_bytes())["revision"] is None
    assert (
        refresh_status.check(status_path, now=ENDED) == "refresh_unavailable"
    )


def test_enabled_without_path_reports_config_error(monkeypatch, tmp_path):
    configured = settings.parse(
        {"enabled": True, "refresh_check": True}, tmp_path
    )
    assert refresh_status.check(None) == "refresh_config"
    monkeypatch.setattr(
        settings, "read_urls", lambda *_: {"refresh": "configured"}
    )
    monkeypatch.setattr(operator, "_office_origin", lambda _: None)
    config = SimpleNamespace(heartbeat=configured, state_root=tmp_path)
    assert operator.heartbeat_report(config)["code"] == "refresh_config"


def test_status_write_failure_fails_scheduled_cli(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(
        refresh_status, "PATH", tmp_path / "missing/last-run.json"
    )
    monkeypatch.setattr(
        k3s_refresh_status.k3s_release_units,
        "show",
        lambda *_: {
            "NextElapseUSecRealtime": "",
        },
    )
    assert (
        k3s_refresh.main([str(tmp_path / "bad-config.json"), "--scheduled"])
        == 1
    )
    assert capsys.readouterr().err == "refresh_status_write_failed\n"

"""Check the start and promotion windows against the timer."""

import re
from configparser import ConfigParser
from datetime import date, datetime, time, timedelta, timezone
from unittest.mock import patch

import pytest

from depositarai.operations.deployment.refresh import timing
from depositarai.operations.deployment.refresh.record import start_on
from depositarai.operations.deployment.release.units import render_units
from depositarai.operations.shared.paths import repository_root

STARTED = start_on(date(2026, 12, 15))
PREFIX = "depositarai-k3s-"


def _unit(name):
    unit = ConfigParser()
    unit.read(repository_root() / f"deploy/systemd/{PREFIX}{name}")
    return unit


def _limit(name):
    """Return how long the program and its last command can take."""
    service = _unit(f"{name}.service.example")["Service"]
    limits = [service[key] for key in service if key.startswith("timeout")]
    return timedelta(minutes=sum(int(x.removesuffix("min")) for x in limits))


@pytest.mark.parametrize("start", timing.STARTS)
def test_a_night_is_apart_from_the_hourly_check_and_midnight(start):
    root = repository_root()
    files = render_units(root, root, root, time.fromisoformat(start))

    def at(name):
        unit = files[f"{PREFIX}{name}.timer"].decode()
        return re.search(r"OnCalendar=\S+ (\S+) UTC", unit)[1]

    begin, facts = (
        datetime.combine(STARTED, time.fromisoformat(at(name)), timezone.utc)
        for name in ("refresh", "find-facts")
    )
    assert begin.strftime("%H:%M") == start
    midnight = datetime.combine(STARTED, time(), timezone.utc)
    first = midnight + timedelta(minutes=int(at("visibility").split(":")[1]))
    checks = [first + timedelta(hours=hour) for hour in range(24)]
    for check in checks:
        # The check has the lock, which both others need.
        ends = check + _limit("visibility")
        assert not check <= begin <= ends and not check <= facts <= ends
    # If the refresh covered two checks, an alarm would come every night.
    ends = begin + _limit("refresh")
    assert sum(begin < check < ends for check in checks) == 1
    assert ends < facts
    assert (facts + _limit("find-facts")).date() == STARTED.date()


def test_the_guide_names_the_first_and_the_last_start():
    guide = repository_root() / "docs/guide/operations/nightly-refresh.md"
    first, second, *_, last = timing.STARTS
    assert f"{first}, {second} and so on, up to {last}" in guide.read_text()


@pytest.mark.parametrize("start", ["00:30", "19:30"])
def test_the_limits_of_the_refresh_follow_its_start(start):
    begin = start_on(STARTED, time.fromisoformat(start))
    settings = {"start": start}
    assert not timing.window(begin - timedelta(seconds=1), settings)
    schedule = timing.window(begin, settings)
    assert schedule.prepare_end == begin + timing.PREPARE_BUDGET
    assert schedule.promote_start == begin + timing.PROMOTE_AFTER
    assert schedule.promote_end == begin + timing.PROMOTE_BEFORE


@pytest.mark.parametrize(
    ("elapsed", "budget"),
    [
        (timedelta(microseconds=-1), None),
        (timedelta(0), 3900),
        (timedelta(minutes=2, microseconds=-1), 3780.000001),
        (timedelta(minutes=2), None),
        (timedelta(minutes=65), None),
        (timedelta(minutes=70), None),
    ],
)
def test_prepare_window(elapsed, budget):
    now = STARTED + elapsed
    schedule = timing.window(now)
    if budget is None:
        assert schedule is None
    else:
        assert (schedule.prepare_end - now).total_seconds() == budget
        assert (schedule.promote_start - schedule.prepare_end).seconds == 300
        assert (schedule.promote_end - schedule.promote_start).seconds == 300


@pytest.mark.parametrize(
    ("elapsed", "budget"),
    [
        (timedelta(minutes=70, microseconds=-1), None),
        (timedelta(minutes=70), 300),
        (timedelta(minutes=73, microseconds=-1), 120.000001),
        (timedelta(minutes=73), None),
        (timedelta(minutes=75), None),
    ],
)
def test_promotion_admission(elapsed, budget):
    now = STARTED + elapsed
    schedule = timing.window(STARTED)
    with patch.object(timing, "datetime") as clock:
        clock.now.return_value = now
        with patch.object(timing.time, "monotonic", return_value=100):
            if budget is None:
                with pytest.raises(timing.RefreshDeferredError):
                    timing.promotion_deadline(schedule, 1000)
            else:
                deadline = timing.promotion_deadline(schedule, 1000)
                assert deadline == 100 + budget


def test_do_not_wait_for_a_promotion_that_would_leave_no_time_to_verify():
    schedule = timing.window(STARTED)
    with (
        patch.object(timing, "datetime") as clock,
        patch.object(timing, "time") as timer,
    ):
        clock.now.return_value = schedule.promote_start - timedelta(seconds=10)
        timer.monotonic.return_value = 100
        with pytest.raises(timing.RefreshDeferredError):
            timing.wait_for_promotion(schedule, 110 + timing.VERIFY_RESERVE)
        timer.sleep.assert_not_called()


def test_host_units_match_operator_windows():
    units = repository_root() / "deploy" / "systemd"
    timer, service = ConfigParser(), ConfigParser()
    timer.read(units / "depositarai-k3s-refresh.timer")
    service.read(units / "depositarai-k3s-refresh.service.example")
    _, start, zone = timer["Timer"]["OnCalendar"].split()
    assert zone == "UTC"
    assert not timer["Timer"].getboolean("Persistent")
    assert service["Service"].getboolean("NoNewPrivileges")
    assert int(service["Service"]["UMask"], 8) == 0o077
    assert (
        service["Service"]["ExecStart"].split()[-1]
        == "--record-scheduled-result"
    )
    now = datetime.fromisoformat(f"2026-12-18T{start}+00:00")
    schedule = timing.window(now)
    assert schedule.prepare_end - now == timing.PREPARE_BUDGET
    timeout = service["Service"]["TimeoutStartSec"]
    minutes = int(timeout.removesuffix("min"))
    assert now + timedelta(
        minutes=minutes
    ) == schedule.promote_end + timedelta(minutes=1)


def test_the_guide_leaves_the_site_alone_until_systemd_stops_the_refresh():
    root = repository_root()
    service = ConfigParser()
    service.read(
        root / "deploy/systemd/depositarai-k3s-refresh.service.example"
    )
    minutes = int(service["Service"]["TimeoutStartSec"].removesuffix("min"))
    late = STARTED + timedelta(minutes=2)
    assert timing.window(late - timedelta(seconds=1))
    assert not timing.window(late)
    limits = STARTED - timedelta(minutes=5), late + timedelta(minutes=minutes)
    expected = tuple(limit.strftime("%H:%M") for limit in limits)
    window = r"(\d\d:\d\d) (?:to|and|到) (\d\d:\d\d) UTC"
    found = [
        (path.name, times)
        for path in (root / "docs/guide").rglob("*.md")
        for times in re.findall(window, path.read_text())
    ]
    assert found
    assert not [row for row in found if row[1] != expected]
    nightly = (root / "docs/guide/operations/nightly-refresh.md").read_text()
    assert f"{expected[1]} | systemd stops" in nightly
    assert f"{minutes} minutes after its start" in nightly


def test_the_first_night_in_the_guide_matches_the_timer():
    guide = repository_root() / "docs/guide"
    utc = STARTED.strftime("%H:%M")
    taiwan = (STARTED + timedelta(hours=8)).strftime("%H:%M").lstrip("0")
    switch = (STARTED + timing.PROMOTE_AFTER).strftime("%H:%M")
    install = (guide / "operations/install.md").read_text()
    assert f"{utc} UTC ({taiwan} the next morning in Taiwan)" in install
    assert f"move to it at {switch} UTC" in install
    assert f"every day at {utc} UTC" in install
    for name in ("operations.md", "operations.zh-TW.md"):
        page = (guide / name).read_text()
        assert f"{utc}–" in page, name
        assert f"{taiwan}–" in page, name
    nightly = (guide / "operations/nightly-refresh.md").read_text()
    assert f"| {utc} |" in nightly
    assert f"| {switch} |" in nightly

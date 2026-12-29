"""Check the event, base and error handling of the local entry point."""

import subprocess
import sys
from unittest.mock import Mock

import pytest

from depositarai.operations.shared.paths import repository_root
from scripts.ci.runner import (
    ci_image_dev,
)

ROOT = repository_root()
# Start above zero and exceed the lane limit, as a host's CI slice can.
CPUS = list(range(4, 12))


pytestmark = pytest.mark.usefixtures("all_cpus")


@pytest.fixture
def start(monkeypatch):
    """Call the entry point with a stand-in for the run."""
    monkeypatch.setattr(ci_image_dev, "git", lambda *_: str(ROOT))
    monkeypatch.setattr(ci_image_dev, "stop_on_signals", lambda: None)
    monkeypatch.setattr(ci_image_dev, "run_dev", Mock(return_value=0))

    def main(*options, **variables):
        for name in ("CI_DEV_BASE", "CI_DEV_EVENT", "LANES"):
            monkeypatch.delenv(name, raising=False)
        for name, value in variables.items():
            monkeypatch.setenv(name, value)
        monkeypatch.setattr(sys, "argv", ["ci_image_dev.py", *options])
        return ci_image_dev.main()

    return main


def test_ci_dev_reports_a_pull_timeout(start, capsys):
    ci_image_dev.run_dev.side_effect = subprocess.TimeoutExpired(
        ["docker", "pull"], ci_image_dev.PULL_TIMEOUT
    )
    assert start() == 1
    assert "timed out" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("options", "variables", "comparison"),
    [
        ((), {}, ("", "pull_request")),
        ((), {"CI_DEV_BASE": "a", "CI_DEV_EVENT": "push"}, ("a", "push")),
        (("--base", "b", "--event", "push"), {}, ("b", "push")),
        ((), {"CI_DEV_EVENT": "schedule"}, ("", "schedule")),
        (("--base", "b"), {"CI_DEV_BASE": "a"}, ("b", "pull_request")),
    ],
)
def test_ci_dev_compares_what_was_asked_for(
    start, options, variables, comparison
):
    assert start(*options, **variables) == 0
    ci_image_dev.run_dev.assert_called_once_with(
        ROOT, *comparison, "", expected_commit=""
    )


@pytest.mark.parametrize(
    ("options", "variables", "message"),
    [
        (("--event", "pull"), {}, "the event must be one of"),
        ((), {"CI_DEV_EVENT": "pull"}, "the event must be one of"),
        (("--lanes", "lint"), {}, "unrecognized arguments"),
        (("lint",), {}, "unrecognized arguments"),
    ],
)
def test_ci_dev_refuses_an_unknown_input(
    start, capsys, options, variables, message
):
    with pytest.raises(SystemExit) as stopped:
        start(*options, **variables)
    assert stopped.value.code == 2
    assert message in capsys.readouterr().err
    ci_image_dev.run_dev.assert_not_called()

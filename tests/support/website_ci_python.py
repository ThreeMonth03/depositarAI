"""Simulate the website CI python client in shell tests."""

import os
import signal
import sys
import time

from tests.support.website_ci_client import (
    arguments,
    mode,
    record,
    root,
    suite,
    wait_for_marker,
)


def arm_pull_budget(collect):
    def collect_with_fixture_budget(process, budget):
        if process.args[:2] == ["docker", "pull"]:
            wait_for_marker("pull-pid", process)
            budget.deadline = time.monotonic() + 0.8
        return collect(process, budget)

    return collect_with_fixture_budget


if __name__ == "__main__":
    record("python")
    if arguments[:3] == [
        "-B",
        "scripts/ci/registry.py",
        "background-pull",
    ] and mode in {"cached", "timeout", "stubborn-timeout"}:
        from scripts.ci import registry

        if mode == "cached":
            from unittest.mock import patch

            # Only the cached result's timing record uses the fixture clock.
            with patch.object(registry.time, "monotonic", return_value=0):
                sys.exit(registry._background_pull(arguments[3:]))
        assert registry.PULL_TIMEOUT == 180
        # Start the short fixture deadline after the fake client has started.
        registry._collect = arm_pull_budget(registry._collect)
        sys.exit(registry._background_pull(arguments[3:]))
    if arguments[:2] == ["-B", "scripts/ci/registry.py"]:
        os.execv(sys.executable, [sys.executable, *arguments])
    if arguments == ["-B", "-m", "scripts.ci.web_images"]:
        from scripts.ci import registry
        from scripts.ci.web_images import pull_suite_images

        registry._Budget.sleep = lambda budget, delay: None
        sys.exit(pull_suite_images(os.environ["DEPOSITAR_WEB_CI_SUITE"]))
    if (
        arguments[:3] == ["-B", "-m", "scripts.ci.web_sessions"]
        and mode == "redis-client"
    ):
        from pathlib import Path

        from scripts.ci import registry

        registry._Budget.sleep = lambda budget, delay: None
        from scripts.ci.web_sessions import prepare

        prepare(Path(arguments[3]), arguments[4])
        sys.exit(0)
    if mode == "contract-failure" and "web_contract" in arguments:
        sys.exit(17)
    is_oss = any(item.startswith("oss_") for item in arguments)
    is_bootstrap = any(
        arg.endswith("::NativeBootstrapTests") for arg in arguments
    )
    if is_oss or (suite == "browser" and is_bootstrap):
        (root / "work-started").touch()
        if suite in {"all", "browser"} and mode not in {
            "cached",
            "redis-client",
        }:
            wait_for_marker("pull-pid")
        if mode == "early-failure":
            sys.exit(19)
        signals = {"signal-term": signal.SIGTERM, "signal-int": signal.SIGINT}
        if mode in signals:
            os.kill(os.getppid(), signals[mode])
            sys.exit(0)
    if arguments == ["-"] or arguments[:1] == [
        "scripts/validate_search_web.py"
    ]:
        sys.stdin.read()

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
)

if __name__ == "__main__":
    record("python")
    if arguments[:3] == [
        "-B",
        "scripts/ci/registry.py",
        "background-pull",
    ] and mode in {"timeout", "stubborn-timeout"}:
        from scripts.ci import registry

        assert registry.PULL_TIMEOUT == 180
        registry.PULL_TIMEOUT = 0.8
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
            deadline = time.monotonic() + 3
            while not (root / "pull-pid").exists():
                if time.monotonic() > deadline:
                    sys.exit(24)
                time.sleep(0.005)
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

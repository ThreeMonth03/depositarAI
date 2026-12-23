"""Simulate the website CI python client in shell tests."""

import os
import sys
import time
from pathlib import Path

from tests.support.website_ci_client import (
    arguments,
    fail_here,
    job,
    mode,
    record,
    start_work,
    wait_for_marker,
)


def arm_pull_budget(collect):
    def collect_with_fixture_budget(process, budget):
        if process.args[:2] == ["docker", "pull"]:
            wait_for_marker("pull-pid", process)
            budget.deadline = time.monotonic() + 0.8
        return collect(process, budget)

    return collect_with_fixture_budget


def background_pull():
    from scripts.ci.images import registry

    assert registry.PULL_TIMEOUT == 180
    if mode == "cached":
        # Expire a hung inspect before the outer shell test times out.
        registry.PULL_TIMEOUT = 5
    else:
        # Start the fixture deadline after the fake pull has started.
        registry._collect = arm_pull_budget(registry._collect)
    sys.exit(registry._background_pull(arguments[3:]))


def pull_job_images():
    from scripts.ci.images import registry
    from scripts.ci.web import web_images

    if job == "private-website-oss-policy":
        start_work()
        fail_here()
    registry._Budget.sleep = lambda self, delay: None
    sys.exit(web_images.pull_job_images(arguments[-1]))


def prepare_sessions():
    from scripts.ci.images import registry
    from scripts.ci.web.web_sessions import prepare

    registry._Budget.sleep = lambda self, delay: None
    prepare(Path(arguments[3]), arguments[4])


if __name__ == "__main__":
    record("python")
    module = arguments[2] if arguments[:2] == ["-B", "-m"] else ""
    registry_action = arguments[:2] == ["-B", "scripts/ci/images/registry.py"]
    if (
        registry_action
        and arguments[2] == "background-pull"
        and mode in {"cached", "timeout", "stubborn-timeout"}
    ):
        background_pull()
    if registry_action or module == "depositarai.operations.dockerfile":
        os.execv(sys.executable, [sys.executable, *arguments])
    if module == "scripts.ci.web.web_images":
        pull_job_images()
    if module == "scripts.ci.web.web_sessions" and mode == "redis-client":
        prepare_sessions()
    if module == "pytest":
        fail_here()

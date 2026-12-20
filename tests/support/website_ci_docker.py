"""Simulate the website CI docker client in shell tests."""

import json
import os
import signal
import sys
import time
from pathlib import Path

from tests.support.website_ci_client import (
    arguments,
    mode,
    record,
    root,
    wait_for_marker,
)

if __name__ == "__main__":
    record("docker")
    probe = "mirror.gcr.io/library/python@"
    if (
        arguments[:1] == ["build"]
        and os.environ.get("DEPOSITAR_TEST_FAILED_BUILD")
        == arguments[arguments.index("-t") + 1]
    ):
        print("fixture Python build refused", file=sys.stderr)
        sys.exit(29)
    if (
        mode == "style-failure"
        and "ruff" in arguments
        and "check" in arguments
    ):
        sys.exit(26)
    if mode == "browser-failure" and arguments[-2:] == ["npm", "test"]:
        sys.exit(27)
    if mode == "redis-client" and arguments[0] == "--host":
        command = arguments[4:]
        cached = root / "redis-image"
        if command[:2] == ["image", "inspect"]:
            if not cached.exists():
                sys.exit(1)
            print(json.dumps({"Id": "fixture-image"}))
        if command[0] == "pull":
            failed = root / "redis-first-attempt"
            if not failed.exists():
                failed.touch()
                sys.exit("toomanyrequests: Rate exceeded")
            cached.touch()
        if command[0] == "compose":
            assert cached.exists()
            client = Path(arguments[3])
            plugin = client / "cli-plugins/docker-compose"
            installed = root / "runner-docker/cli-plugins/docker-compose"
            assert plugin.resolve(strict=True) == installed
            assert not (client / "config.json").exists()
            file = Path(command[command.index("-f") + 1])
            model = json.loads(file.read_bytes())
            assert set(model["services"]) == {"session-redis"}
            assert model["networks"]["private"]["internal"]
            if "up" in command:
                assert command[command.index("--pull") + 1] == "never"
        sys.exit(0)
    if (
        mode == "redis-client"
        and "redis:" in arguments[-1]
        and arguments[0] in {"image", "pull"}
    ):
        sys.exit("current context refused Redis")
    if arguments[:2] == ["image", "inspect"]:
        if "playwright" in arguments[-1]:
            if mode == "cached" and os.environ.get(
                "DEPOSITAR_TEST_STALL_BROWSER_INSPECT"
            ):
                (root / "inspect-pid").write_text(str(os.getpid()))
                signal.pause()
            image_cached = mode in {"cached", "redis-client", "missing-marker"}
            sys.exit(0 if image_cached else 1)
        if mode == "registry-limit" and arguments[-1].startswith(probe):
            sys.exit(1)
        print("sha256:" + "a" * 64)
    if arguments[:1] == ["pull"] and arguments[-1].startswith(probe):
        attempt = root / "probe-pull-attempt"
        if not attempt.exists():
            attempt.touch()
            sys.exit("toomanyrequests: Rate exceeded")
        sys.exit(0)
    if arguments[:1] == ["pull"]:
        if mode in {
            "early-failure",
            "signal-term",
            "signal-int",
            "stubborn-timeout",
        }:
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
        if mode == "stubborn-timeout":
            child = os.fork()
            if not child:
                time.sleep(10)
                os._exit(0)
            (root / "child-pid").write_text(str(child))
            record("pull-child")
        ready = root / "pull-pid.tmp"
        ready.write_text(str(os.getpid()))
        ready.replace(root / "pull-pid")
        # Stalled pulls must stay alive until the registry budget expires.
        if mode in {
            "early-failure",
            "signal-term",
            "signal-int",
            "timeout",
            "stubborn-timeout",
        }:
            time.sleep(10)
        wait_for_marker("work-started")
        if mode == "pull-failure":
            sys.exit(23)
        record("pull-completed")

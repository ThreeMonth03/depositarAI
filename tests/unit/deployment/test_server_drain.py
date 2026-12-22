"""Exercise the shipped Uvicorn commands with a held in-flight request."""

import asyncio
import json
import os
import signal
import socket
import subprocess
import sys
import time
from http.client import HTTPConnection
from pathlib import Path

import pytest

from search.operations.shared.paths import repository_root

pytestmark = pytest.mark.integration

ROOT = repository_root()
DRAIN_ALLOWANCE_SECONDS = 130
# The response stays open this long after shutdown starts. A server whose
# graceful timeout is shorter cancels the request and exits during the hold.
HOLD_SECONDS = 3
RESPONSE = b"request finished\n"
FACTORIES = {
    "api": "search.api.conversation.app:create_app",
    "web": "search.web.app:create_app",
}


async def released():
    """Wait for the parent's byte on stdin without a blocking thread.

    A thread blocked on stdin would keep the process alive after a short
    graceful timeout cancels the request, which would hide the early exit.
    """
    loop = asyncio.get_running_loop()
    ready = loop.create_future()
    loop.add_reader(0, lambda: ready.done() or ready.set_result(None))
    try:
        await ready
    finally:
        loop.remove_reader(0)
    return os.read(0, 1)


def drain_fixture():
    async def app(scope, receive, send):
        if scope["type"] == "lifespan":
            await receive()
            await send({"type": "lifespan.startup.complete"})
            await receive()
            await send({"type": "lifespan.shutdown.complete"})
            return
        await receive()
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-length", str(len(RESPONSE)).encode())],
            }
        )
        assert await released() == b"1"
        await send({"type": "http.response.body", "body": RESPONSE})

    return app


def image_options(role):
    dockerfile = ROOT / "deploy/docker" / role / "Dockerfile"
    cmd = next(
        line.removeprefix("CMD ")
        for line in dockerfile.read_text().splitlines()
        if line.startswith("CMD ")
    )
    launch = json.loads(cmd)
    assert launch[:4] == ["python", "-m", "uvicorn", FACTORIES[role]]
    options = launch[4:]
    timeout = options.index("--timeout-graceful-shutdown") + 1
    # The chart's grace period and the hold below both rely on this value.
    assert int(options[timeout]) == DRAIN_ALLOWANCE_SECONDS > HOLD_SECONDS
    return options


def with_shutdown_timeout(options, seconds):
    timeout = options.index("--timeout-graceful-shutdown") + 1
    return [*options[:timeout], str(seconds), *options[timeout + 1 :]]


def exits_within(process, seconds):
    try:
        process.wait(seconds)
    except subprocess.TimeoutExpired:
        return False
    return True


def wait_for_log(process, log, marker):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        output = log.read_text()
        if marker in output:
            return
        assert process.poll() is None, output
        time.sleep(0.02)
    pytest.fail(f"Missing {marker!r} in server log\n{log.read_text()}")


def drain_held_request(options, tmp_path):
    """Hold a response across SIGTERM and check that it still completes."""
    log = tmp_path / "server.log"
    with (
        socket.create_server(("127.0.0.1", 0)) as listener,
        log.open("wb") as out,
    ):
        port = listener.getsockname()[1]
        fd = listener.fileno()
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                f"{Path(__file__).stem}:{drain_fixture.__name__}",
                *options,
                "--app-dir",
                str(Path(__file__).resolve().parent),
                "--fd",
                str(fd),
            ],
            stdin=subprocess.PIPE,
            stdout=out,
            stderr=subprocess.STDOUT,
            pass_fds=(fd,),
        )
    connection = HTTPConnection("127.0.0.1", port, timeout=10)
    with process:
        try:
            wait_for_log(process, log, "Application startup complete")
            connection.request("GET", "/slow")
            response = connection.getresponse()
            assert response.status == 200
            process.send_signal(signal.SIGTERM)
            wait_for_log(process, log, "Waiting for connections to close")
            assert not exits_within(process, HOLD_SECONDS), log.read_text()
            process.stdin.write(b"1")
            process.stdin.flush()
            assert response.read() == RESPONSE
            assert process.wait(10) in (0, -signal.SIGTERM), log.read_text()
            assert "Finished server process" in log.read_text()
        finally:
            connection.close()
            if process.poll() is None:
                process.kill()


@pytest.mark.parametrize("role", sorted(FACTORIES))
def test_server_drains_held_request_after_sigterm(role, tmp_path):
    drain_held_request(image_options(role), tmp_path)


def test_drain_check_fails_with_a_one_second_shutdown_timeout(tmp_path):
    options = with_shutdown_timeout(image_options("api"), 1)
    with pytest.raises(AssertionError, match="graceful shutdown exceeded"):
        drain_held_request(options, tmp_path)

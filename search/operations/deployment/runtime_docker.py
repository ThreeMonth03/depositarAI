"""Bounded local Docker client shared by verified private runtime workflows.

Callers own command and runtime-authority policy. The client retains fixed
operator diagnostics, an isolated CLI environment and per-workflow budgets.
The default command runner and image JSON parsing remain owned by image_build.
"""

from __future__ import annotations

import re
import subprocess
import time

from search.operations.deployment.images import build as image_build
from search.operations.shared.bounded_process import (
    MAX_INPUT_BYTES,
    valid_input,
)

MAX_COMMANDS = 64
TOTAL_SECONDS = 1800
_CONTAINER_ID = re.compile(r"[0-9a-f]{64}\Z")


class InferenceError(ValueError):
    """Fixed operator errors without command output, Env, secrets or bytes."""


def _stdin_options(input_bytes, max_input_bytes):
    if not valid_input(input_bytes, max_input_bytes):
        raise InferenceError("inference_input_invalid")
    if input_bytes is None:
        return {}
    options = {"input_bytes": input_bytes}
    if max_input_bytes != MAX_INPUT_BYTES:
        options["max_input_bytes"] = max_input_bytes
    return options


class Docker:
    """Reuse shared bounded pipe capture, with this workflow's closed
    budget.
    """

    def __init__(
        self,
        client,
        runner,
        *,
        deadline=None,
        max_commands=MAX_COMMANDS,
        verify_client=None,
    ):
        if type(max_commands) is not int or not 1 <= max_commands <= 128:
            raise InferenceError("inference_command_budget_invalid")
        self.max_commands = max_commands
        if verify_client is not None and not callable(verify_client):
            raise InferenceError("inference_client_guard_invalid")
        self.verify_client = verify_client
        self.prefix = [
            "docker",
            "--host",
            image_build.DOCKER_HOST,
            "--config",
            str(client),
        ]
        self.environment = {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
        }
        self.runner = image_build._run if runner is None else runner
        self.deadline = (
            time.monotonic() + TOTAL_SECONDS if deadline is None else deadline
        )
        self.calls, self.total_bytes = 0, 0

    def call(
        self,
        arguments,
        *,
        timeout=30,
        input_bytes=None,
        max_input_bytes=MAX_INPUT_BYTES,
    ):
        stdin = _stdin_options(input_bytes, max_input_bytes)
        if self.verify_client is not None:
            self.verify_client()
        self.calls += 1
        remaining = self.deadline - time.monotonic()
        if self.calls > self.max_commands or remaining <= 0:
            raise InferenceError("inference_command_budget")
        try:
            result = self.runner(
                self.prefix + arguments,
                timeout=min(timeout, remaining),
                environment=dict(self.environment),
                **stdin,
            )
            if self.verify_client is not None:
                self.verify_client()
            return self._checked_stdout(result)
        except InferenceError:
            raise
        except subprocess.TimeoutExpired:
            raise InferenceError("inference_command_timeout") from None
        except image_build.ImageBuildError as error:
            if str(error) == "image_build_command_timeout":
                raise InferenceError("inference_command_timeout") from None
            raise InferenceError("inference_command_failed") from None
        except (OSError, ValueError, subprocess.SubprocessError, UnicodeError):
            raise InferenceError("inference_command_failed") from None

    def _checked_stdout(self, result):
        streams = [
            value.encode("utf-8") if type(value) is str else value
            for value in (result.stdout, result.stderr)
        ]
        if (
            any(type(value) is not bytes for value in streams)
            or type(result.returncode) is not int
        ):
            raise InferenceError("inference_command_invalid")
        size = sum(map(len, streams))
        self.total_bytes += size
        if (
            size > image_build.MAX_OUTPUT_BYTES
            or self.total_bytes > image_build.MAX_TOTAL_OUTPUT_BYTES
        ):
            raise InferenceError("inference_output_limit")
        if time.monotonic() > self.deadline:
            raise InferenceError("inference_command_timeout")
        if result.returncode != 0:
            raise InferenceError("inference_command_failed")
        return streams[0]

    def inspect(self, reference, *, platform=None):
        arguments = ["image", "inspect"]
        if platform is not None:
            if platform != "linux/amd64":
                raise InferenceError("inference_image_platform_invalid")
            arguments += ["--platform", platform]
        value = image_build._json(
            self.call([*arguments, "--format", "{{json .}}", reference])
        )
        if type(value) is not dict:
            raise InferenceError("inference_image_inspection_invalid")
        return value


def _container_ids(raw):
    try:
        ids = raw.decode("ascii").splitlines()
    except UnicodeError:
        raise InferenceError("inference_container_inventory_invalid") from None
    if len(set(ids)) != len(ids) or any(
        _CONTAINER_ID.fullmatch(value) is None for value in ids
    ):
        raise InferenceError("inference_container_inventory_invalid")
    return ids

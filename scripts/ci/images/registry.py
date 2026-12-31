"""Retry transient registry failures when fetching pinned CI images."""

import json
import os
import re
import signal
import subprocess
import sys
import time
from contextlib import ExitStack, suppress
from pathlib import Path

BAKE = Path("deploy/docker/bake.json")
DOCKER_HUB_MIRROR = "mirror.gcr.io"
IMAGE_ID = re.compile(r"sha256:[a-f0-9]{64}")
OFFICIAL_BASE = re.compile(
    r"^(?:FROM[ \t]+(?:--platform=\S+[ \t]+)?|ARG[ \t]+\w+=)"
    r"((?:docker\.io/library/)?([\w.-]+)"
    r"(?::[\w.-]+)?@(sha256:[0-9a-f]{64}))(?=\s|$)",
    re.IGNORECASE | re.MULTILINE,
)
BACKOFF = (5, 15, 45)
PULL_TIMEOUT = 180
BUILD_TIMEOUT = 600
TIMEOUT_ERROR = "CI registry operation exceeded its time budget."
PERMANENT = re.compile(
    r"manifest unknown|name unknown|not found|does not exist|"
    r"pull access denied|unauthorized|denied:|"
    r"cannot connect to the docker daemon|failed to connect to the docker api|"
    r"digest[^\n]*(?:mismatch|did not match|does not match|invalid|"
    r"verification failed)|(?:unexpected|invalid) digest|"
    r"(?:does not match|verification failed for)[^\n]*digest",
    re.IGNORECASE,
)
TRANSIENT = re.compile(
    r"toomanyrequests|too many requests|rate (?:limit )?exceeded|"
    r"\b(?:http(?:/\d(?:\.\d)?)?|status(?: code)?|"
    r"unexpected status(?: code)?(?: from [^\n]+?| https?://\S+))"
    r"(?:\s*[:=]\s*|\s+)(?:429|5\d\d)\b|"
    r"\b5\d\d (?:internal server error|bad gateway|service unavailable|"
    r"gateway timeout)\b|"
    r"connection (?:reset|refused|closed|aborted|timed out)|broken pipe|"
    r"unexpected eof|: eof\s*$|i/o timeout|tls handshake timeout|"
    r"\bclient\.timeout exceeded while awaiting headers\b|"
    r"context deadline exceeded|temporary failure in name resolution|"
    r"network is unreachable|"
    # GitHub's registry can deny a layer that it accepted a second earlier.
    r"unknown blob|blob unknown",
    re.IGNORECASE | re.MULTILINE,
)
BUILD_REGISTRY_FAILURE = re.compile(
    r"failed to (?:resolve source metadata|fetch (?:anonymous|oauth) token|"
    r"do request: (?:GET|HEAD) |pull (?:image|manifest))|httpReadSeeker|"
    r"unexpected status from (?:GET|HEAD) request",
    re.IGNORECASE,
)


class _BudgetExpiredError(Exception):
    pass


class _CancelledError(Exception):
    pass


class _Budget:
    def __init__(self, seconds, *, background=False):
        self.deadline = time.monotonic() + seconds
        self.background = background
        self.cancelled_by = None
        self.interval = float("inf")

    def cancel(self, signum, _frame):
        # Defer cancellation until the supervisor can clean up any spawned
        # process group, including when a signal arrives during Popen.
        self.cancelled_by = self.cancelled_by or signum

    def remaining(self):
        if self.cancelled_by is not None:
            raise _CancelledError(self.cancelled_by)
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise _BudgetExpiredError
        return remaining

    def sleep(self, delay):
        until = time.monotonic() + delay
        while (pause := until - time.monotonic()) > 0:
            time.sleep(min(pause, self.remaining(), self.interval))
        self.remaining()


def _collect(process, budget):
    while True:
        try:
            _, error = process.communicate(
                timeout=min(budget.remaining(), budget.interval)
            )
        except subprocess.TimeoutExpired:
            continue
        budget.remaining()
        return process.returncode, error or ""


def _docker(command, budget, *, environment=None, quiet=False):
    budget.remaining()
    process = subprocess.Popen(
        command,
        env=environment,
        stdout=subprocess.DEVNULL if quiet or budget.background else None,
        stderr=subprocess.DEVNULL if quiet else subprocess.PIPE,
        text=True,
        errors="replace",
        start_new_session=True,
    )
    with process:
        try:
            return _collect(process, budget)
        finally:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)


def _bounded(operation, budget, *, cancel_on=()):
    with ExitStack() as handlers:
        for signum in cancel_on:
            previous = signal.signal(signum, budget.cancel)
            handlers.callback(signal.signal, signum, previous)
        if cancel_on:
            budget.interval = 0.2
        try:
            return operation()
        except _BudgetExpiredError:
            print(TIMEOUT_ERROR, file=sys.stderr)
            return 124
        except _CancelledError as cancelled:
            return 128 + cancelled.args[0]


# The last delay is None, and that turn always returns.
def _retry(operation, budget):  # noqa: RET503
    for delay in (*BACKOFF, None):
        status, error = operation()
        if (
            status <= 0
            or delay is None
            or PERMANENT.search(error)
            or not TRANSIENT.search(error)
        ):
            return status if status >= 0 else 128 - status
        print(
            f"Registry request failed. Retrying in {delay}s.", file=sys.stderr
        )
        budget.sleep(delay)


def _transfer(command, budget, environment=None):
    status, error = _docker(command, budget, environment=environment)
    sys.stderr.write(error)
    return status, error


def _pull_images(images, budget, docker_command, environment):
    for image in images:
        pull = [*docker_command, "pull", image]
        status, _ = _docker(
            [*docker_command, "image", "inspect", image],
            budget,
            environment=environment,
            quiet=True,
        )
        if status:
            print(f"Pulling CI image {image}", flush=True)
            status = _retry(
                lambda pull=pull: _transfer(pull, budget, environment),
                budget,
            )
            if status:
                return status
    return 0


def pull_images(images, *, docker_command=("docker",), environment=None):
    """Ensure pinned images are present within one pull budget."""
    budget = _Budget(PULL_TIMEOUT)
    return _bounded(
        lambda: _pull_images(images, budget, docker_command, environment),
        budget,
    )


def push_image(tag, *, timeout):
    """Push a tagged image under the retry rules of a pull."""
    budget = _Budget(timeout)
    command = ["docker", "push", tag]
    return _bounded(
        lambda: _retry(lambda: _transfer(command, budget), budget), budget
    )


def _build(command, budget):
    status, output = _docker(command, budget)
    sys.stderr.write(output)
    error = next(
        (
            line
            for line in reversed(output.splitlines())
            if line.startswith("ERROR: ") and "failed to solve:" in line
        ),
        "",
    )
    # Build output can include unrelated network errors from Dockerfile steps.
    return status, error if BUILD_REGISTRY_FAILURE.search(error) else ""


def mirror_build_contexts(dockerfile):
    """Bind digest-pinned official FROM images and base ARG defaults."""
    for ref, name, digest in dict.fromkeys(
        OFFICIAL_BASE.findall(dockerfile.read_text(encoding="utf-8"))
    ):
        yield f"{ref}=docker-image://{DOCKER_HUB_MIRROR}/library/{name}@{digest}"


def bake_target(target, arguments):
    """Build one Bake target, preserving pinned mirrors and retry limits."""
    recipe = json.loads(BAKE.read_bytes())["target"][target]
    source = Path(recipe["context"]) / recipe["dockerfile"]
    command = ["docker", "buildx", "bake", "--progress=plain", "-f", str(BAKE)]
    for context in mirror_build_contexts(source):
        command.extend(("--set", f"{target}.contexts.{context}"))
    command.extend((*arguments, target))
    budget = _Budget(BUILD_TIMEOUT)
    return _bounded(
        lambda: _retry(lambda: _build(command, budget), budget),
        budget,
        cancel_on=(signal.SIGTERM, signal.SIGINT),
    )


def built_image(metadata, target):
    """Return the ID of a loaded image from Bake's metadata file."""
    record = json.loads(Path(metadata).read_text(encoding="utf-8"))[target]
    # The classic store uses config IDs. Containerd may use indexes.
    image = record.get("containerimage.config.digest") or record.get(
        "containerimage.digest", ""
    )
    if not IMAGE_ID.fullmatch(image):
        raise ValueError(f"{target}: expected a built image ID from Bake")
    return image


def _background_pull(images):
    started = time.monotonic()
    budget = _Budget(PULL_TIMEOUT, background=True)
    status = _bounded(
        lambda: _pull_images(images, budget, ("docker",), None),
        budget,
        cancel_on=(signal.SIGTERM,),
    )
    elapsed = int(time.monotonic() - started)
    print(f"CI_PHASE phase=browser-image seconds={elapsed} exit={status}")
    return status


if __name__ == "__main__":
    action, *arguments = sys.argv[1:]
    if action == "background-pull":
        sys.exit(_background_pull(arguments))
    if action == "pull":
        sys.exit(pull_images(arguments))
    if action == "bake":
        target, *options = arguments
        sys.exit(bake_target(target, options))
    if action == "image-id":
        metadata, target = arguments
        print(built_image(metadata, target))
        sys.exit()
    sys.exit(f"Unknown registry operation: {action}")

"""Retry transient registry failures when fetching pinned CI images."""

import json
import os
import re
import signal
import subprocess
import sys
import time
from contextlib import ExitStack, contextmanager, suppress
from functools import partial
from pathlib import Path
from tempfile import TemporaryFile

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from search.operations import image_recipes

BAKE = image_recipes.BAKE
DOCKER_HUB_MIRROR = "mirror.gcr.io"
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
    r"network is unreachable",
    re.IGNORECASE | re.MULTILINE,
)
BUILD_REGISTRY_FAILURE = re.compile(
    r"failed to (?:resolve source metadata|fetch (?:anonymous|oauth) token|"
    r"do request: (?:GET|HEAD) |pull (?:image|manifest))|httpReadSeeker|"
    r"unexpected status from (?:GET|HEAD) request",
    re.IGNORECASE,
)


class _BudgetExpired(Exception):
    pass


class _Cancelled(Exception):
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
            raise _Cancelled(self.cancelled_by)
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise _BudgetExpired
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


def _docker(command, budget, *, environment=None, quiet=False, stdout=None):
    budget.remaining()
    process = subprocess.Popen(
        command,
        env=environment,
        stdout=subprocess.DEVNULL if quiet or budget.background else stdout,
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
        except _BudgetExpired:
            print(TIMEOUT_ERROR, file=sys.stderr)
            return 124
        except _Cancelled as cancelled:
            return 128 + cancelled.args[0]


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


def _pull(command, budget, environment):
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
                lambda: _pull(pull, budget, environment),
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


def _inspect_image(budget, reference, *options):
    command = [
        "docker",
        "buildx",
        "imagetools",
        "inspect",
        *options,
        reference,
    ]
    with TemporaryFile() as output:

        def attempt():
            output.seek(0)
            output.truncate()
            status, error = _docker(command, budget, stdout=output)
            sys.stderr.write(error)
            return status, error

        status = _retry(attempt, budget)
        if status:
            raise subprocess.CalledProcessError(status, command)
        output.seek(0)
        return output.read()


@contextmanager
def image_inspections():
    """Share one registry read budget across the pin and its child."""
    try:
        yield partial(_inspect_image, _Budget(PULL_TIMEOUT))
    except _BudgetExpired as error:
        raise TimeoutError(TIMEOUT_ERROR) from error


def _build(command, budget, environment):
    status, output = _docker(command, budget, environment=environment)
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
    document = json.loads(BAKE.read_bytes())
    recipe = document["target"][target]
    source = Path(recipe["context"]) / recipe["dockerfile"]
    command = ["docker", "buildx", "bake", "--progress=plain", "-f", str(BAKE)]
    for context in mirror_build_contexts(source):
        command.extend(("--set", f"{target}.contexts.{context}"))
    return _run_build(
        [*command, *arguments, target],
        (signal.SIGTERM, signal.SIGINT),
        {
            **os.environ,
            **image_recipes.recipe_variables(Path.cwd(), document, [target]),
        },
    )


def _run_build(command, cancel_on, environment):
    budget = _Budget(BUILD_TIMEOUT)
    return _bounded(
        lambda: _retry(lambda: _build(command, budget, environment), budget),
        budget,
        cancel_on=cancel_on,
    )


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
    sys.exit(f"Unknown registry operation: {action}")

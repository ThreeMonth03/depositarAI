"""Record and read the dispatcher inputs of a CI check."""

import json
import os
from pathlib import Path

DISPATCH_INPUTS = ("SUITE", "MAKEFLAGS", "MAKEOVERRIDES", "CI_SKIPPED_IMAGES")
HOSTED_INVOCATION_DIR = Path("/opt/ci-runtime/ci-invocations")


def invocation_directory() -> Path:
    return Path(os.environ.get("CI_INVOCATION_DIR") or HOSTED_INVOCATION_DIR)


def record_invocation(name: str, argv: list[str], suites: list[str]) -> None:
    if (
        os.environ.get("CI_INVOCATION_DIR")
        or os.environ.get("GITHUB_ACTIONS") == "true"
    ):
        directory = invocation_directory()
        # Hosted metadata jobs also record invocations without provisioning.
        directory.mkdir(parents=True, exist_ok=True)
        payload = {
            "argv": argv,
            "suites": suites,
            "environment_key": os.environ.get("CI_ENVIRONMENT_KEY"),
            "inputs": {name: os.environ.get(name) for name in DISPATCH_INPUTS},
        }
        (directory / f"{name}.json").write_text(
            json.dumps(payload), encoding="utf-8"
        )


def read_invocation(directory: Path, name: str) -> dict:
    try:
        return {
            "invocation": json.loads(
                (directory / f"{name}.json").read_text(encoding="utf-8")
            )
        }
    except FileNotFoundError:
        return {}

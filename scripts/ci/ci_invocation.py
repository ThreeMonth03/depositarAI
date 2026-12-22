"""Record and read the command of a CI check."""

import json
import os
from pathlib import Path


def record_invocation(name: str, argv: list[str], suites: list[str]) -> None:
    if directory := os.environ.get("CI_INVOCATION_DIR"):
        payload = {
            "argv": argv,
            "suites": suites,
            "environment_key": os.environ.get("CI_ENVIRONMENT_KEY"),
        }
        Path(directory, f"{name}.json").write_text(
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

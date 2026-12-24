"""Check that ruff.toml still finds what each selected rule is for."""

import json
import subprocess
from pathlib import Path

import pytest

from depositarai.operations.shared.paths import repository_root

ROOT = repository_root()
SAMPLE = Path(__file__).parents[1] / "fixtures" / "ruff-rules.py.txt"
EVERYWHERE = {
    "A001",
    "A004",
    "ASYNC230",
    "ASYNC240",
    "N804",
    "N805",
    "N818",
    "PERF401",
    "PLW0133",
    "PTH100",
    "PTH107",
    "PTH118",
    "PTH123",
    "S605",
    "SIM102",
    "SIM105",
    "SIM905",
    "TRY300",
    "UP006",
    "UP022",
    "UP035",
}
NOT_IN_TESTS = {"ARG001", "B023", "SIM117"}


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("src/depositarai/new.py", EVERYWHERE | NOT_IN_TESTS),
        ("scripts/new.py", EVERYWHERE | NOT_IN_TESTS),
        ("tests/new.py", EVERYWHERE),
    ],
)
def test_policy_covers_the_whole_tree(path, expected):
    # The sample also has an Optional annotation, which must stay valid.
    result = subprocess.run(
        [
            "ruff",
            "check",
            "--config",
            "ruff.toml",
            "--no-cache",
            "--output-format",
            "json",
            "--stdin-filename",
            path,
            "-",
        ],
        cwd=ROOT,
        input=SAMPLE.read_text(encoding="utf-8"),
        capture_output=True,
        text=True,
        check=False,
    )
    assert {row["code"] for row in json.loads(result.stdout)} == expected

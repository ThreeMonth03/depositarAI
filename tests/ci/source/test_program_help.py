"""Start every program that has options, because nothing else may do it."""

import os
import subprocess
import sys

import pytest

from depositarai.operations.shared.paths import repository_root

ROOT = repository_root()


def programs():
    found = {
        path.relative_to(ROOT).as_posix(): path.read_text(encoding="utf-8")
        for folder in ("scripts", "src")
        for path in ROOT.glob(f"{folder}/**/*.py")
    }
    return sorted(
        path
        for path, source in found.items()
        if "ArgumentParser(" in source and "\nif __name__ ==" in source
    )


@pytest.mark.parametrize("path", programs())
def test_a_program_explains_its_options(path):
    module = path.removeprefix("src/").removesuffix(".py").replace("/", ".")
    result = subprocess.run(
        [sys.executable, "-B", "-m", module, "--help"],
        cwd=ROOT,
        env={**os.environ, "PYTHONPATH": "src:."},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "usage: " in result.stdout

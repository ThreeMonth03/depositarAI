"""Load the historical producer from a pinned Git object."""

from pathlib import Path
import subprocess
import sys
from types import ModuleType
from unittest import mock


BASELINE = "634aab1eec4e3e861d6a60ef6448aaed748b9fe3"
PRE_MTLS = "13ea0232850fa1df6881e96560e24ff99d88e701"


def historical_module(path, revision=BASELINE):
    module = ModuleType("depositar_baseline." + Path(path).stem)
    module.__file__ = path
    repo = Path(__file__).resolve().parents[4]
    source = subprocess.check_output(
        [
            "git",
            "--no-replace-objects",
            "-C",
            repo,
            "show",
            f"{revision}:{path}",
        ],
        timeout=15,
    )
    with mock.patch.dict(sys.modules, {module.__name__: module}):
        exec(compile(source, path, "exec"), module.__dict__)
    return module

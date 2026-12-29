"""Run the check for unused Python code on a small project."""

import os
import re
import subprocess
import sys
from importlib.util import find_spec
from pathlib import Path

import pytest

from depositarai.operations.shared.paths import repository_root

SCRIPT = "scripts/ci/source/python-unused.sh"


@pytest.mark.skipif(not find_spec("vulture"), reason="needs Vulture")
def test_code_that_nothing_or_only_a_test_uses_is_found(tmp_path):
    source = (repository_root() / SCRIPT).read_text()
    files = {
        # The script reads each file that has an exception.
        **dict.fromkeys(re.findall(r'(?m)^  "(\S+\.py):', source), ""),
        "src/depositarai/flow.yaml": "  class: depositarai.new.Search\n",
        "tests/test_new.py": "left_over()\n",
        SCRIPT: source,
    }
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    path = f"{Path(sys.executable).parent}:{os.environ['PATH']}"

    def check(text, name="src/depositarai/new.py"):
        new = tmp_path / name
        new.parent.mkdir(parents=True, exist_ok=True)
        new.write_text(text)
        result = subprocess.run(
            ["bash", SCRIPT],
            cwd=tmp_path,
            check=False,
            capture_output=True,
            text=True,
            env={**os.environ, "PATH": path},
        )
        new.write_text("")
        return result

    chart = "deploy/charts/site/files/start.py"
    assert check("value = 1\n", chart).returncode == 0
    assert check("class Search:\n    pass\n").returncode == 0
    left_over = "def left_over():\n    pass\n"
    for text, finding, *name in (
        (left_over, "unused function 'left_over'"),
        (left_over, "unused function 'left_over'", chart),
        # The flow had this step before.
        ("class ReadMessage:\n    pass\n", "unused class 'ReadMessage'"),
        ("def create_app(unread):\n    pass\n", "unused variable 'unread'"),
    ):
        result = check(text, *name)
        assert result.returncode == 3
        assert finding in result.stdout

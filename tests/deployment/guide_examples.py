"""Read the commands of an operator page and run them with stand-ins."""

import os
import subprocess
from pathlib import Path
from textwrap import dedent

GUIDE = Path("docs/guide/operations/visitor-data.md")
OPENING = GUIDE.with_name("open-to-visitors.md")


def example(marker, page=GUIDE):
    for block in page.read_text().split("```")[1::2]:
        if marker in block:
            return dedent(block.split("\n", 1)[1])
    raise AssertionError(marker)


def run(script, **env):
    return subprocess.run(
        ["bash", "-c", script],
        env={"PATH": os.environ["PATH"], **env},
        capture_output=True,
        text=True,
        check=False,
    )

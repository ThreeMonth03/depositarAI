"""Read commands from the handbook, so that a test runs what a reader types."""

import re
import shlex

from depositarai.operations.shared.paths import repository_root

PAGES = repository_root() / "docs/guide/operations"


def commands_under(page, heading, language="(?:ba)?sh", block=1):
    """Return the commands of a block under a heading of an operations page."""
    text = (PAGES / page).read_text()
    # A shell comment inside a fence can look like a heading.
    sections = r"^ {0,3}(#{1,6})[ \t]+(.*)$|^ *```([^\n]*)\n([\s\S]*?)^ *```$"
    rank = 0
    commands = []
    for marks, title, label, body in re.findall(sections, text, re.M):
        if marks:
            if rank and len(marks) <= rank:
                break
            if not rank and title.rstrip() == heading:
                rank = len(marks)
        elif rank and re.fullmatch(language, label):
            commands.append(body)
    if not rank:
        raise ValueError(f"Missing heading: {heading}")
    return commands[block - 1]


def refresh_options(page, heading, command):
    """Leave the launcher and fixture settings path to the CLI test."""
    words = shlex.split(commands_under(page, heading))
    prefix = [
        "as_refresh",
        "python3",
        "-I",
        "-B",
        "scripts/depositarai.py",
        command,
        "$REFRESH_CONFIG",
    ]
    assert words[: len(prefix)] == prefix
    return words[len(prefix) :]

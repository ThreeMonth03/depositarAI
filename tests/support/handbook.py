"""Read commands from the handbook, so that a test runs what a reader types."""

import re

from depositarai.operations.shared.paths import repository_root

PAGES = repository_root() / "docs/guide/operations"


def commands_under(page, heading, language="(?:ba)?sh"):
    """Return the first commands under this heading of an operations page."""
    _, section = (PAGES / page).read_text().split(f"# {heading}\n", 1)
    block = rf"^ *```{language}\n(.*?)```$"
    return re.search(block, section, re.M | re.S)[1]

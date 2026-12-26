"""Read commands from the handbook, so that a test runs what a reader types."""

import re

from depositarai.operations.shared.paths import repository_root

PAGES = repository_root() / "docs/guide/operations"


def commands_under(page, heading, language="(?:ba)?sh", block=1):
    """Return the commands of a block under a heading of an operations page."""
    _, section = (PAGES / page).read_text().split(f"# {heading}\n", 1)
    fence = rf"^ *```{language}\n(.*?)```$"
    return re.findall(fence, section, re.M | re.S)[block - 1]

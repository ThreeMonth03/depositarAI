"""Print the first commands, or another block, under a heading.

  python -m tests.deployment.k3s.install.page HEADING [PAGE [BLOCK]]

The hosted installation runs only these, as a reader would.
"""

import sys

from tests.support.handbook import commands_under


def main(heading, page="install.md", block="1", language="(?:ba)?sh"):
    print(commands_under(page, heading, language, block=int(block)), end="")


if __name__ == "__main__":
    main(*sys.argv[1:])

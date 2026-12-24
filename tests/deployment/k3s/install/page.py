"""Print the first commands under a heading of the installation page.

  python -m tests.deployment.k3s.install.page HEADING [PAGE]

The hosted installation runs only these, as a reader would.
"""

import sys

from tests.support.handbook import commands_under


def main(heading, page="install.md"):
    print(commands_under(page, heading), end="")


if __name__ == "__main__":
    main(*sys.argv[1:])

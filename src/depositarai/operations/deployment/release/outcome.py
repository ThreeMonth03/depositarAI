"""Say at the end of a release what it did to the site."""

import sys

# The upgrade ends with 1 if the site is as before, and with this status if
# it has changed something and hasn't seen which version runs.
HALFWAY = 3
PAGE = "docs/guide/operations/release.md#how-it-ended"


def show(step: str, status: int, revision: str = ""):
    """Name a version only if the release has seen that it runs.

    No step before the upgrade changes the site. After a signal, and if the
    release printed nothing itself, nobody knows how far it came.
    """
    if step == "release.finished":
        print(f"Result: the new version runs, {revision[:12]}.")
        return
    text = "the site is as it was before this release."
    if step == "release.launch" or (step == "release.upgrade" and status != 1):
        text = (
            "it isn't sure which version runs. Leave the maintenance page on."
        )
    print(f"Result: {text} See {PAGE}.", file=sys.stderr)


if __name__ == "__main__":
    _, last_step, ended, commit = sys.argv
    show(last_step, int(ended), commit)

"""Search in an installed site as a browser does, and check the answer.

python -m tests.deployment.k3s.install.first_search [before]

With ``before``, the site runs the version before, which can have old faults.
"""

import json
import os
import sys
import time
from pathlib import Path

from depositarai.operations.capacity import Site

ADDRESS = "http://127.0.0.1:18083"
QUESTION = "想找路燈的用電資料"
SLOW = Path.home() / "slow-search"


def ask():
    """Return the answer to one question in a new conversation."""
    site = Site(ADDRESS)
    token = json.loads(site("POST", "/api/session", {})[2])["token"]
    body = {"query": QUESTION, "version": 0}
    status, _, raw = site("POST", "/api/turn", body, token)
    site("DELETE", "/api/session", token=token)
    return status, json.loads(raw)


def wait_for_page(seconds=60):
    """The way into the site opens a moment after its command starts."""
    deadline = time.monotonic() + seconds
    while True:
        try:
            status, _, page = Site(ADDRESS)("GET", "/")
        except OSError:
            if time.monotonic() > deadline:
                raise
            time.sleep(1)
        else:
            assert status == 200 and b'<div id="root">' in page, status
            return


def main():
    wait_for_page()
    started = time.monotonic()
    status, answer = ask()
    seconds = time.monotonic() - started
    print(json.dumps(answer, ensure_ascii=False)[:4000])
    result = answer["result"]
    assert status == 200 and result["status"] not in {
        "degraded",
        "unavailable",
    }
    titles = [card["title"] for card in result["search"]["cards"]]
    assert titles and "路燈" in titles[0], titles
    print(f"Found {len(titles)} datasets in {seconds:.1f} s.")
    warnings = result["search"]["warnings"]
    print(f"Warnings: {warnings}")
    # A branch runs with the images of `main`, which can have old faults too.
    own_images = os.environ.get("GITHUB_REF") == "refs/heads/main"
    if (
        own_images
        and sys.argv[1:] != ["before"]
        and "vector_recall_unavailable" in warnings
    ):
        # A busy runner can make one search of a trial slow. A second try at
        # once would find nothing, because the model is loaded by then.
        assert not SLOW.exists(), "two searches used only keywords"
        SLOW.touch()


if __name__ == "__main__":
    sys.exit(main())

"""Archive old metadata runs while retaining evidence read by the product."""

import os
import re
from contextlib import ExitStack

from search.operations.deployment import catalog_stop
from search.operations.metadata import sync

RECENT_RUNS = 16
RUN_ID = re.compile(r"[0-9a-f]{32}")
_CANDIDATES = (
    "candidate.json",
    *(name for name, _ in catalog_stop.ROOT_RECORDS),
)


def summary(store):
    """Report the number of entries subject to the sync limit."""
    try:
        with ExitStack() as stack:
            cache = catalog_stop._open(stack, store.fd, "cache")
            runs = catalog_stop._open(stack, cache, "runs")
            count = len(os.listdir(runs))
    except FileNotFoundError:
        count = 0
    except (OSError, ValueError):
        count = None
    return {"count": count, "limit": sync.MAX_RUNS}

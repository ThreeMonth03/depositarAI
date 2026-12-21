"""Summarize the local metadata cache."""

import os
from contextlib import ExitStack

from search.operations.metadata import sync
from search.operations.shared import private_io


def summary(store):
    """Report the number of entries subject to the sync limit."""
    try:
        with ExitStack() as stack:
            cache = private_io.open_child_directory(store.fd, "cache")
            stack.callback(os.close, cache)
            runs = private_io.open_child_directory(cache, "runs")
            stack.callback(os.close, runs)
            count = len(os.listdir(runs))
    except FileNotFoundError:
        count = 0
    except (OSError, ValueError):
        count = None
    return {"count": count, "limit": sync.MAX_RUNS}

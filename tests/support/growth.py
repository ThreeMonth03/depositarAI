"""Compare how the cost of an operation grows with its input."""

from itertools import islice, product
from time import thread_time

# The clock can stand still for a few microseconds, so a shorter time is
# mostly noise and can even be zero.
MEASURABLE_SECONDS = 0.001


def cost_ratio(operation, short, long, *, rounds=7):
    """Return how many times more CPU time the long input needs.

    The operation gets an input and an ending to read after it. Each call
    has a new ending of the same length, so a cache can't answer for it.

    The clock counts only this thread, and each cost is the best of several
    alternating rounds. Other programs on the machine barely change the
    ratio, unlike an elapsed time. Linear work costs as many times more as
    the input is longer. Backtracking or repeated scans cost far more.
    A fast operation runs more often in each round, with both inputs.
    """
    # No reader knows a word with these letters.
    endings = map("".join, product("jkqv", repeat=12))
    repeats = 1
    while True:
        costs = {short: [], long: []}
        for _ in range(rounds):
            for value, samples in costs.items():
                batch = list(islice(endings, repeats))
                started = thread_time()
                for ending in batch:
                    operation(value, ending)
                samples.append(thread_time() - started)
        if min(costs[short]) >= MEASURABLE_SECONDS:
            return min(costs[long]) / min(costs[short])
        repeats *= 2

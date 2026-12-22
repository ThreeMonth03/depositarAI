"""Compare how the cost of an operation grows with its input."""

from time import thread_time


def cost_ratio(operation, short, long, *, rounds=7):
    """Return how many times more CPU time the long input needs.

    The clock counts only this thread, and each cost is the best of several
    alternating rounds. Other programs on the machine barely change the
    ratio, unlike an elapsed time. Linear work costs as many times more as
    the input is longer. Backtracking or repeated scans cost far more.
    """
    costs = {short: [], long: []}
    for _ in range(rounds):
        for value, samples in costs.items():
            started = thread_time()
            operation(value)
            samples.append(thread_time() - started)
    return min(costs[long]) / min(costs[short])

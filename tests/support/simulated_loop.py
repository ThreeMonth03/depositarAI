"""Run a coroutine on a simulated clock, so that waiting takes no time."""

import asyncio
from collections.abc import Coroutine
from typing import Any
from unittest.mock import patch


class SimulatedLoop(asyncio.SelectorEventLoop):
    """Jump to the next timer instead of waiting for it."""

    def __init__(self):
        super().__init__()
        self.now = 0.0
        select = self._selector.select

        def jump(timeout=None):
            assert timeout is not None, "nothing left to wait for"
            self.now += timeout
            return select(0)

        self._selector.select = jump

    def time(self):
        return self.now

    def run_in_executor(self, _executor, call, *arguments):
        """Run it at once, because a thread would need real time."""
        done = self.create_future()
        done.set_result(call(*arguments))
        return done


def simulate(coroutine: Coroutine[Any, Any, Any]):
    """Return the result and the simulated seconds that it took."""
    with asyncio.Runner(loop_factory=SimulatedLoop) as runner:
        loop = runner.get_loop()
        with patch("time.monotonic", loop.time):
            return runner.run(coroutine), loop.time()

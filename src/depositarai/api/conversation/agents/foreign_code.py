"""Run the code of the operator, so that it can't stop or block the site.

Python can't end a thread. Code that never returns keeps its thread until the
API restarts. So each tool and each agent has a few threads of its own, and
when all of them hang, only this tool or agent is out of order.
"""

import asyncio
from collections.abc import Callable
from contextlib import suppress
from threading import Thread
from typing import Any

# As many as there can be searches at the same time.
MAX_THREADS = 4


class ForeignCode:
    def __init__(self):
        self.running = 0

    async def run(
        self, function: Callable[..., Any], *arguments: Any, seconds: float
    ) -> Any:
        """Return the result of a function in the code of the operator.

        :raises TimeoutError: if it takes too long, or if older calls still
            hang.
        """
        if self.running >= MAX_THREADS:
            raise TimeoutError
        loop = asyncio.get_running_loop()
        outcome = loop.create_future()

        def settle(result: Any, error: Exception | None):
            self.running -= 1
            if outcome.done():
                return  # Nobody waits any more.
            if error is None:
                outcome.set_result(result)
            else:
                outcome.set_exception(error)

        def work():
            result = error = None
            try:
                result = function(*arguments)
            except Exception as raised:  # noqa: BLE001
                # The caller waits for it.
                error = raised
            except BaseException as raised:  # noqa: BLE001
                # exit() in a tool would end the whole API. Only the name of
                # the class is sure to run no more code of the operator.
                error = RuntimeError(type(raised).__name__)
            with suppress(RuntimeError):  # The API stops at this moment.
                loop.call_soon_threadsafe(settle, result, error)

        # The API doesn't wait for such a thread when it stops.
        Thread(target=work, daemon=True).start()
        self.running += 1
        async with asyncio.timeout(seconds):
            return await outcome

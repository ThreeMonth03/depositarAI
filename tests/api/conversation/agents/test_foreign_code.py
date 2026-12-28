"""Check that no function of an operator can stop or block the site."""

import asyncio
import threading

import pytest

from depositarai.api.conversation.agents import foreign_code
from depositarai.api.conversation.agents.foreign_code import (
    MAX_THREADS,
    ForeignCode,
    ThreadsBusyError,
    ThreadTimeoutError,
)


def test_a_result_and_an_error_arrive():
    async def used():
        threads = ForeignCode()
        assert await threads.run(max, 1, 2, seconds=5) == 2
        with pytest.raises(ZeroDivisionError):
            await threads.run(divmod, 1, 0, seconds=5)
        assert threads.running == 0

    asyncio.run(used())


class Unspeakable(BaseException):
    def __repr__(self):
        raise ValueError("no words")


@pytest.mark.parametrize(
    "error", [SystemExit, KeyboardInterrupt, StopIteration, Unspeakable]
)
def test_code_that_wants_to_exit_only_fails(error):
    def leave():
        raise error

    async def used():
        threads = ForeignCode()
        with pytest.raises(RuntimeError, match=error.__name__):
            await threads.run(leave, seconds=5)
        assert threads.running == 0

    asyncio.run(used())


def test_a_thread_that_never_starts_takes_no_place(monkeypatch):
    class NoThread:
        def __init__(self, **_options):
            pass

        def start(self):
            raise RuntimeError("can't start new thread")

    monkeypatch.setattr(foreign_code, "Thread", NoThread)
    threads = ForeignCode()
    with pytest.raises(RuntimeError, match="can't start"):
        asyncio.run(threads.run(max, 1, 2, seconds=5))
    assert threads.running == 0


def test_code_that_hangs_holds_only_its_own_threads():
    released = threading.Event()

    async def used():
        hanging, other = ForeignCode(), ForeignCode()
        for _ in range(MAX_THREADS):
            with pytest.raises(ThreadTimeoutError):
                await hanging.run(released.wait, seconds=0.01)
        with pytest.raises(ThreadsBusyError):
            await hanging.run(released.wait, seconds=0.01)
        assert hanging.running == MAX_THREADS
        assert await other.run(max, 1, 2, seconds=5) == 2
        released.set()
        while hanging.running:
            await asyncio.sleep(0)
        # As soon as the old calls return, the tool works again.
        assert await hanging.run(max, 1, 2, seconds=5) == 2

    try:
        asyncio.run(used())
    finally:
        released.set()


def test_a_timeout_from_the_tool_itself_keeps_its_cause():
    def stop():
        raise TimeoutError("expired upstream")

    with pytest.raises(TimeoutError, match="expired upstream"):
        asyncio.run(ForeignCode().run(stop, seconds=5))

"""The website of the tests that walk through the orders of a question.

Only the search API and the time are invented. The page's requests go to the
functions of the website that answer them, with a store in memory or in Redis.
"""

import asyncio
from types import SimpleNamespace
from typing import NamedTuple

import httpx

from depositarai.api.shared.admission import ConcurrencyLimit
from depositarai.website_backend.app import _observe_website_turn
from depositarai.website_backend.boundary import problem
from depositarai.website_backend.redis_sessions import TURN_LEASE_SECONDS
from depositarai.website_backend.session_status import session_status
from depositarai.website_backend.sessions import SessionError, Sessions
from depositarai.website_backend.trace import SearchTrace
from depositarai.website_backend.upstream import UpstreamError
from tests.support.web_support import SETTINGS, FakeUpstream
from tests.website_backend.shared_sessions.resent_questions import (
    REQUESTS,
    State,
)

GUEST = "guest:" + "a" * 64


class Asked(NamedTuple):
    search: int
    number: int
    version: int

    @property
    def key(self):
        return self.search, self.number


class Request(FakeUpstream):
    """A request that waits before each step until the walk goes on.

    It is its own search API, so that a reply can't go to another request.
    """

    def __init__(self, asked: Asked):
        super().__init__()
        self.asked = asked
        self.charged = False
        loop = asyncio.get_running_loop()
        self.at_store, self.may_claim = loop.create_future(), asyncio.Event()
        self.at_api, self.outcome = loop.create_future(), loop.create_future()
        self.task: asyncio.Task | None = None

    async def wait_for_claim(self):
        if not self.at_store.done():
            self.at_store.set_result(None)
        await self.may_claim.wait()

    async def turn(self, *args, **options):
        self.at_api.set_result(None)
        await self.outcome
        reply = await super().turn(*args, **options)
        name = (
            f"reply {self.asked.number + 1} of search {self.asked.search + 1}"
        )
        return reply.model_copy(update={"message": name})

    async def reach(self, step: asyncio.Future):
        await asyncio.wait(
            {self.task, step}, return_when=asyncio.FIRST_COMPLETED
        )

    async def finish(self, refusal: UpstreamError | None = None):
        if refusal is None:
            self.outcome.set_result(None)
        else:
            self.outcome.set_exception(refusal)
        await self.task


class MemorySite:
    """One visit to a site that keeps its searches in memory."""

    def __init__(self, owner: str | None):
        self.owner = owner
        self.now = 0.0
        self.stores: list[Sessions] = [Sessions(clock=lambda: self.now)]
        self.trace = SearchTrace(SETTINGS, None)
        self.slots = ConcurrencyLimit(REQUESTS)
        self.tokens: list[str] = []
        self.asked: list[Asked] = []
        self.requests: list[Request] = []
        self.calls = 0

    async def take(self, before: State, action: str):
        if not self.tokens:
            await self._open()
        if action[-1].isdigit():
            verb, number = action.split()
            return await self._work(before, verb, int(number) - 1)
        if action == "look up":
            return await self._look_up(before), self.asked[-1].key
        if action == "New search":
            return await self._new_search(), None
        if action == "lease expires":
            await self.expire(before.holder)
        elif action.startswith("send"):
            if action == "send":
                number = len(before.questions)
                self.asked.append(Asked(before.search, number, before.page))
            await self._send(self.asked[-1])
        return None, None

    async def leave(self):
        for request in self.requests:
            request.task.cancel()
        tasks = [request.task for request in self.requests]
        await asyncio.gather(*tasks, return_exceptions=True)

    async def expire(self, holder: int):
        """The site stops waiting for the API before a lease would end."""
        self.now += TURN_LEASE_SECONDS
        await self.requests.pop(holder).finish(UpstreamError())

    async def arrive(self, request: Request):
        await request.wait_for_claim()

    def _store(self):
        self.calls += 1
        return self.stores[self.calls % len(self.stores)]

    async def _open(self):
        token, _ = await self._store().open(self.owner)
        self.tokens.append(token)

    def _document(self, asked: Asked):
        attempt = f"v2:{asked.version}:{asked.number:032x}"
        token = self.tokens[asked.search]
        return SimpleNamespace(
            data={"version": asked.version, "query": "water"},
            headers=httpx.Headers(
                {"Authorization": "Bearer " + token, "X-Search-Turn": attempt}
            ),
            scope={
                "state": {
                    "owner": self.owner,
                    "request_id": "test",
                    "access": SimpleNamespace(network=None),
                }
            },
        )

    async def _send(self, asked: Asked):
        request, store = Request(asked), self._store()

        async def answer():
            await self.arrive(request)
            return await _observe_website_turn(
                self._document(asked),
                request,
                store,
                store,
                self.slots,
                self.trace,
                "b" * 40,
                None,
            )

        request.task = asyncio.create_task(answer())
        self.requests.append(request)
        await request.reach(request.at_store)

    async def _work(self, before: State, verb: str, position: int):
        request = self.requests[position]
        if verb == "charge":
            request.charged = True
            return None, request.asked.key
        if verb == "claim":
            request.may_claim.set()
            await request.reach(request.at_api)
            if not request.task.done():
                return "accepted", request.asked.key
        elif verb == "release":
            await request.finish(UpstreamError(429, charged=request.charged))
        else:
            await request.finish()
        del self.requests[position]
        answer = self._answer(before, request.asked, request.task.result())
        return answer, request.asked.key

    async def _look_up(self, before: State):
        asked = self.asked[-1]
        try:
            response = await session_status(
                self._document(asked),
                self._store(),
                self.trace,
                FakeUpstream(),
            )
        except SessionError as error:
            response = problem(error.status, error.code)
        return self._answer(before, asked, response)

    @staticmethod
    def _answer(before: State, asked: Asked, response):
        if response.status_code == 204:
            return response["X-Search-Turn-Status"]
        data = response.data
        if "result" in data:
            message = data["result"]["message"]
            return f"{message}, version {data['version']}"
        if response.status_code == 200:
            return data["status"]
        # The page doesn't listen to the requests of an old search any more.
        return (
            "refused"
            if asked.search < before.search
            else data["error"]["code"]
        )

    async def _new_search(self):
        store = self._store()
        try:
            await store.clear(self.tokens[-1], self.owner, lambda _old: {})
        except SessionError as error:
            return error.code
        await self._open()
        return "cleared"

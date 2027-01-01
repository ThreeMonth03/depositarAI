"""CPU-only simulation of API admission and model HTTP exchanges."""

import asyncio
import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from contextvars import Context
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from depositarai.api.shared import backend as backend_module
from depositarai.api.shared import backend_contract, model_slots
from depositarai.api.shared.admission import FairQueue
from depositarai.api.shared.backend import (
    BackendFailure,
    BackendTimeout,
    LocalBackend,
)
from depositarai.api.shared.backend_contract import CallDeadline
from depositarai.api.shared.model_calls import ModelCalls, planner_attempt
from depositarai.api.shared.model_slots import (
    ModelSlots,
    held_model,
    model_caller,
    send_model,
)
from depositarai.api.shared.readiness import BackendReadiness
from depositarai.transport.http import (
    HTTPRequest,
    HTTPResponse,
    ResponseLengthError,
    ResponseTooLargeError,
)
from tests.support.asyncio_support import expire_after

ROLES = {
    "scope": "scope",
    "conversation_second_opinion": "answer",
    "conversation_plan": "answer",
    "conversation_translate": "answer",
    "conversation_overview": "answer",
    "rerank": "rerank",
    "retrieve": "embedding",
    "ready": "embedding",
}


@pytest.mark.parametrize(
    ("role", "headers", "body", "hold"),
    [
        ("answer", (("Content-Length", "99"),), b'{"done":true}', 2078),
        ("answer", (), b'{"done":true}', 0),
        ("answer", (), b'{"done":1}', 2078),
        ("answer", (), b"[]", 2078),
        ("answer", (), b"{", 2078),
        ("answer", (), b"[" * 10000 + b"]" * 10000, 2078),
        ("answer", (), b'{"done":false}', 2078),
        ("summary", (), b'{"done":false}', 2078),
        ("rerank", (), b"{}", 0),
    ],
)
def test_only_a_terminal_reply_releases_the_slot(
    monkeypatch, caplog, role, headers, body, hold
):
    url = "https://example.test/api/chat"
    reply = HTTPResponse(200, headers, body, url)
    check_release(monkeypatch, caplog, role, reply, hold)


@pytest.mark.parametrize(
    ("role", "status", "body", "hold"),
    [
        ("answer", 400, b'{"error":"bad"}', 0),
        ("answer", 500, b'{"error":"bad"}', 0),
        ("answer", 502, b'{"error":"bad"}', 2078),
        ("answer", 503, b"{}", 2078),
        ("rerank", 500, b'{"error":"bad"}', 0),
    ],
)
def test_only_a_confirmed_rejection_frees_a_model(
    monkeypatch, caplog, role, status, body, hold
):
    reply = HTTPResponse(status, (), body, "https://example.test/api/chat")
    check_release(monkeypatch, caplog, role, reply, hold)


@pytest.mark.parametrize(
    "path,turns,hold",
    [
        ("chat/completions", 1, False),
        ("chat/completions", 2, False),
        ("api/chat", 1, False),
        ("api/chat", 2, True),
    ],
)
def test_early_departure_never_counts_for_the_alarm(
    monkeypatch, path, turns, hold
):
    clock = Mock(return_value=100)
    for module in (backend_contract, model_slots):
        monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=clock))
    slots = ModelSlots(turns=turns)
    deadline = CallDeadline(5)

    def transport(*, on_connect):
        on_connect(Mock())
        clock.return_value = deadline.expires - 1
        deadline.cancel()
        raise OSError("read interrupted")

    monkeypatch.setattr(model_slots, "UrllibTransport", transport)
    with pytest.raises(OSError):
        slots.exchange(
            "answer",
            HTTPRequest("POST", f"https://example.test/{path}", ()),
            timeout=5,
            max_bytes=32,
            deadline=deadline,
        )
    samples = slots.metrics()
    assert 'failed_total{role="answer"} 0\n' in samples
    assert 'unconfirmed_total{role="answer"} 0\n' in samples
    assert bool(slots._slots["answer"]._held_until) == hold


@pytest.mark.parametrize("cancel", [False, True])
def test_late_terminal_reply_fails_once_and_frees_slot(monkeypatch, cancel):
    clock = Mock(return_value=100)
    for module in (backend_contract, model_slots):
        monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=clock))
    slots = ModelSlots(answer=2)
    deadline = CallDeadline(5)
    request = HTTPRequest("POST", "https://example.test/api/chat", ())

    def transport(*, on_connect):
        on_connect(Mock())
        clock.return_value = deadline.expires
        if cancel:
            deadline.cancel()
        clock.return_value += 1
        reply = HTTPResponse(200, (), b'{"done":true}', request.url)
        return Mock(send=Mock(return_value=reply))

    monkeypatch.setattr(model_slots, "UrllibTransport", transport)
    with pytest.raises(BackendTimeout):
        slots.exchange(
            "answer", request, timeout=5, max_bytes=32, deadline=deadline
        )
    samples = slots.metrics()
    assert 'failed_total{role="answer"} 1\n' in samples
    assert 'unconfirmed_total{role="answer"} 0\n' in samples
    assert not slots._slots["answer"]._held_until


@pytest.mark.parametrize("cancelled", [False, True])
def test_a_refused_connection_counts_and_holds_no_slot(monkeypatch, cancelled):
    slots = ModelSlots(answer=2)
    request = HTTPRequest("POST", "https://example.test/api/chat", ())
    deadline = CallDeadline(5)

    def send(*args, **kwargs):
        if cancelled:
            deadline.cancel()
        raise ConnectionRefusedError

    transport = Mock(return_value=Mock(send=send))
    monkeypatch.setattr(model_slots, "UrllibTransport", transport)
    with pytest.raises(ConnectionRefusedError):
        slots.exchange(
            "answer", request, timeout=5, max_bytes=32, deadline=deadline
        )
    samples = slots.metrics()
    failed = 0 if cancelled else 1
    assert f'failed_total{{role="answer"}} {failed}\n' in samples
    assert 'unconfirmed_total{role="answer"} 0\n' in samples
    assert not slots._slots["answer"]._held_until


@pytest.mark.parametrize(
    ("error", "holds"),
    [
        (ConnectionResetError, False),
        (BrokenPipeError, False),
        (ResponseTooLargeError, True),
        (ResponseLengthError, True),
        (OSError, True),
    ],
)
def test_only_a_server_that_hangs_up_frees_its_slot(monkeypatch, error, holds):
    """A crash of Ollama must not end the AI search until its hold expires."""
    slots = ModelSlots(turns=2)
    request = HTTPRequest("POST", "https://example.test/api/chat", ())

    def transport(*, on_connect):
        on_connect(Mock())
        raise error

    monkeypatch.setattr(model_slots, "UrllibTransport", transport)
    with pytest.raises(error):
        slots.exchange(
            "answer",
            request,
            timeout=5,
            max_bytes=32,
            deadline=CallDeadline(5),
        )
    assert 'unconfirmed_total{role="answer"} 1\n' in slots.metrics()
    assert bool(slots._slots["answer"]._held_until) is holds


def test_a_call_that_hangs_until_its_deadline_counts(monkeypatch):
    """Its caller gives up in the same moment, but didn't leave early."""
    clock = Mock(return_value=100)
    for module in (backend_contract, model_slots):
        monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=clock))
    slots = ModelSlots()
    deadline = CallDeadline(5)

    def transport(*, on_connect):
        on_connect(Mock())
        clock.return_value = deadline.expires
        deadline.cancel()
        raise OSError("read interrupted")

    monkeypatch.setattr(model_slots, "UrllibTransport", transport)
    request = HTTPRequest("POST", "https://example.test/api/chat", ())
    with pytest.raises(OSError):
        slots.exchange(
            "answer", request, timeout=5, max_bytes=32, deadline=deadline
        )
    assert 'unconfirmed_total{role="answer"} 1\n' in slots.metrics()


@pytest.mark.parametrize(
    ("role", "path", "status", "error", "cancelled", "failed"),
    [
        ("rerank", "rank", 504, "timeout", False, 1),
        ("rerank", "rank", 504, "timeout", True, 0),
        ("rerank", "rank", 503, "ranking_unavailable", True, 0),
        ("rerank", "rank", 503, "busy", False, 0),
        ("answer", "api/chat", 503, "worker", True, 0),
        ("answer", "api/chat", 404, "no model", False, 0),
        ("scope", "v1/chat/completions", 500, "upstream", False, 1),
        ("answer", "v1/chat/completions", 429, "quota", False, 0),
    ],
)
def test_server_errors_count_only_for_active_calls(
    monkeypatch, role, path, status, error, cancelled, failed
):
    slots = ModelSlots(turns=2)
    request = HTTPRequest("POST", f"https://example.test/{path}", ())
    body = json.dumps({"error": error}).encode()
    deadline = CallDeadline(5)

    def send(*args, **kwargs):
        if cancelled:
            deadline.cancel()
        return HTTPResponse(status, (), body, request.url)

    def transport(*, on_connect):
        on_connect(Mock())
        return Mock(send=send)

    monkeypatch.setattr(model_slots, "UrllibTransport", transport)
    with pytest.raises(BackendTimeout) if cancelled else nullcontext():
        slots.exchange(
            role, request, timeout=5, max_bytes=64, deadline=deadline
        )
    samples = slots.metrics()
    assert f'failed_total{{role="{role}"}} {failed}\n' in samples
    assert f'unconfirmed_total{{role="{role}"}} 0\n' in samples
    assert not slots._slots[role]._held_until


def test_a_reply_from_another_address_cannot_free_the_slot(
    monkeypatch, caplog
):
    reply = HTTPResponse(
        200, (), b'{"done":true}', "https://example.test/other"
    )
    check_release(monkeypatch, caplog, "answer", reply, 2078)


def check_release(monkeypatch, caplog, role, reply, hold):
    request = HTTPRequest("POST", "https://example.test/api/chat", ())

    def transport(*, on_connect):
        on_connect(Mock())
        return Mock(send=Mock(return_value=reply))

    monkeypatch.setattr(
        "depositarai.api.shared.model_slots.UrllibTransport", transport
    )
    slots = ModelSlots(turns=2)
    result = slots.exchange(
        role, request, timeout=5, max_bytes=32000, deadline=CallDeadline(5)
    )
    assert result == reply
    count = int(bool(hold))
    assert f'unconfirmed_total{{role="{role}"}} {count}\n' in slots.metrics()
    assert [json.loads(line) for line in caplog.messages] == (
        [
            {
                "event": "model_completion_unconfirmed",
                "request_id": None,
                "role": role,
                "hold_seconds": hold,
            }
        ]
        if hold
        else []
    )


@pytest.mark.parametrize(
    ("addresses", "shared"),
    [
        ({}, set()),
        # The path is part of the format, not of the server.
        (
            {
                "ANSWER": "http://ollama.test:11434/v1",
                "SCOPE": "http://Ollama.test:11434",
            },
            {"answer", "scope"},
        ),
        (
            {"ANSWER": "https://A.test/v1", "SCOPE": "https://a.test:443/"},
            {"answer", "scope"},
        ),
        (
            {"ANSWER": "http://a.test/v1", "SCOPE": "https://a.test/v1"},
            set(),
        ),
        (
            {
                "SUMMARY": "https://models.test/v1",
                "SCOPE": "https://models.test/v1",
            },
            {"summary", "scope"},
        ),
        (
            {
                "ANSWER": "http://ollama.test:11434/v1",
                "SUMMARY": "http://ollama.test:11435/v1",
                "SCOPE": "http://other.test:11434/v1",
            },
            set(),
        ),
    ],
)
def test_each_server_has_one_slot(monkeypatch, addresses, shared):
    for role, address in addresses.items():
        monkeypatch.setenv(f"SEARCH_API_{role}_ADDRESS", address)
    slots = ModelSlots(answer=2, scope=1)._slots
    roles = {"answer", "summary", "scope", "rerank", "embedding"}
    assert slots.keys() == roles
    assert len(set(slots.values())) == len(roles) - max(0, len(shared) - 1)
    assert len({slots[role] for role in shared}) == bool(shared)
    # The settings of the answer model decide how many calls share it.
    assert slots["scope"].capacity == (2 if "scope" in shared else 1)
    assert slots["summary"].capacity == slots["answer"].capacity == 2


def test_question_has_its_own_slot_unless_the_server_is_shared(monkeypatch):
    address = "https://reader.test/v1"
    monkeypatch.setenv("SEARCH_API_QUESTION_ADDRESS", address)
    slots = ModelSlots(answer=2)
    assert slots._slots["question"] is not slots._slots["answer"]
    assert slots._slots["question"].capacity == 2
    monkeypatch.setenv("SEARCH_API_SCOPE_ADDRESS", address)
    slots = ModelSlots(answer=2)
    assert slots._slots["question"] is slots._slots["scope"]
    assert not slots.separate_scope()


def test_scrape_describes_the_deadline_once():
    samples = ModelSlots().metrics()
    help_line = "# HELP depositar_model_call_elapsed_seconds "
    assert samples.count(help_line) == 1
    assert (
        "nearest its deadline" in samples.split(help_line)[1].splitlines()[0]
    )


def test_scrape_pairs_the_most_overdue_call_with_its_own_limit(monkeypatch):
    slots = ModelSlots(answer=2)
    request = HTTPRequest("POST", "https://example.test/api/chat", ())
    reply = HTTPResponse(200, (), b'{"done":true}', request.url)
    clock = Mock(return_value=100)
    monkeypatch.setattr(
        "depositarai.api.shared.model_slots.time",
        SimpleNamespace(monotonic=clock),
    )

    def call(limit):
        return slots.exchange(
            "answer",
            request,
            timeout=limit,
            max_bytes=32,
            deadline=CallDeadline(1000),
        )

    def send(*args, **kwargs):
        if clock.return_value == 100:
            clock.return_value = 110
            with pytest.raises(BackendTimeout):
                Context().run(call, 5)
            assert 'elapsed_seconds{role="answer"} 30\n' in slots.metrics()
        else:
            waiting = CallDeadline(1000)
            changed = slots._slots["answer"]._changed
            with (
                patch.object(
                    changed, "wait", side_effect=lambda _: waiting.cancel()
                ),
                pytest.raises(BackendTimeout),
            ):
                Context().run(
                    slots.exchange,
                    "answer",
                    request,
                    timeout=3,
                    max_bytes=32,
                    deadline=waiting,
                )
            assert waiting.stopped.is_set()
            clock.return_value = 130
            samples = slots.metrics()
            assert 'elapsed_seconds{role="answer"} 20\n' in samples
            # The name that the alarm of an older monitoring reads.
            assert 'model_age_seconds{role="answer"} 20\n' in samples
            assert 'limit_seconds{role="answer"} 5\n' in samples
        return reply

    def transport(*, on_connect):
        on_connect(Mock())
        return Mock(send=send)

    monkeypatch.setattr(
        "depositarai.api.shared.model_slots.UrllibTransport", transport
    )
    assert call(60) == reply
    assert 'elapsed_seconds{role="answer"} 0\n' in slots.metrics()
    assert 'unconfirmed_total{role="answer"} 0\n' in slots.metrics()


class FakeRunnerBackend(LocalBackend):
    operations = frozenset(ROLES)

    def dispatch(self, operation, payload):
        caller = payload.get("caller", "probe")
        role = ROLES[operation]
        url = f"http://{role}.test/{operation}/{caller}"
        reply = send_model(
            role,
            None,
            HTTPRequest("POST", url, (), b'{"options":{"num_predict":2048}}'),
            timeout=5,
            max_bytes=4096,
        )
        if reply.status != 200:
            raise ValueError("runner error")
        if operation == "ready":
            return {"ready": True, "documents": 1}
        return {"done": True}


class FakeRunners:
    def __init__(self):
        self.loop = asyncio.get_running_loop()
        self.starts = asyncio.Queue()
        self.gates = {}
        self.errors = set()
        self.lost = set()
        self.timed_out = set()
        self.cancelled = Event()

    def add(self, *calls):
        self.gates.update({call: Event() for call in calls})

    def transport(self, *, on_connect):
        return FakeTransport(self, on_connect)

    async def started(self, operation, caller):
        actual = await asyncio.wait_for(self.starts.get(), 2)
        if actual != (operation, caller):
            raise AssertionError(f"unexpected model exchange {actual!r}")

    def finish(self, operation, caller):
        self.gates[(operation, caller)].set()

    def finish_all(self):
        for gate in self.gates.values():
            gate.set()

    def shutdown(self, _mode):
        self.cancelled.set()


class FakeTransport:
    def __init__(self, runners, on_connect):
        self.runners = runners
        self.on_connect = on_connect

    def send(self, request, *, timeout, max_bytes):
        runners = self.runners
        self.on_connect(runners)
        _, operation, caller = request.url.rsplit("/", 2)
        call = operation, caller
        runners.loop.call_soon_threadsafe(runners.starts.put_nowait, call)
        if call in runners.timed_out:
            raise TimeoutError
        if not runners.gates[call].wait(min(timeout, 3)):
            raise TimeoutError
        if call in runners.lost:
            raise OSError("simulated disconnect")
        if call in runners.errors:
            return HTTPResponse(503, (), b'{"error":"busy"}', request.url)
        return HTTPResponse(200, (), b'{"done":true}', request.url)


class ModelSlotsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.backend = FakeRunnerBackend(scope_slots=1, answer_slots=1)
        self.runners = FakeRunners()
        self.requests = []
        self.calls = ModelCalls()
        self.addAsyncCleanup(self.drain)
        self.enterContext(
            patch(
                "depositarai.api.shared.model_slots.UrllibTransport",
                self.runners.transport,
            )
        )

    async def drain(self):
        self.runners.finish_all()
        await asyncio.gather(*self.requests, return_exceptions=True)

    def launch(self, operation, caller, network="net-a", timeout=4):
        self.runners.add((operation, caller))

        async def run():
            with model_caller(network, self.calls):
                return await self.backend.call(
                    operation, {"caller": caller}, timeout
                )

        task = asyncio.create_task(run())
        self.requests.append(task)
        return task

    @staticmethod
    async def until(predicate):
        async with asyncio.timeout(2):
            while not predicate():
                await asyncio.sleep(0.001)

    async def waiters(self, role, count, *, priority=False):
        slot = self.backend.model_slots._slots[role]
        await self.until(
            lambda: (
                (len(slot._priority) if priority else slot._waiting()) == count
            )
        )

    async def test_stage_overlap_respects_turn_capacity(self):
        for capacity in (1, 4):
            with self.subTest(capacity=capacity):
                await self.simulate(capacity)

    async def simulate(self, capacity):
        self.backend = FakeRunnerBackend(
            turn_slots=capacity, scope_slots=1, answer_slots=1
        )
        line = FairQueue(capacity, private_reserve=1)
        operations = ("scope", "conversation_plan", "rerank")
        for operation in operations:
            self.runners.add((operation, "a"), (operation, "b"))

        async def turn(caller):
            with model_caller(caller):
                async with line.claim(caller, caller):
                    for operation in operations:
                        await self.backend.call(
                            operation, {"caller": caller}, 4
                        )

        # Queue B only after A owns the answer runner.
        a = asyncio.create_task(turn("a"))
        self.requests.append(a)
        await self.runners.started("scope", "a")
        self.runners.finish("scope", "a")
        await self.runners.started("conversation_plan", "a")
        b = asyncio.create_task(turn("b"))
        self.requests.append(b)
        if capacity == 1:
            await self.until(lambda: len(line._line) == 1)
            self.assertTrue(self.runners.starts.empty())
            self.runners.finish("conversation_plan", "a")
            await self.runners.started("rerank", "a")
            self.assertTrue(self.runners.starts.empty())
            self.runners.finish("rerank", "a")
            await self.runners.started("scope", "b")
            self.runners.finish("scope", "b")
            await self.runners.started("conversation_plan", "b")
        else:
            await self.runners.started("scope", "b")
            self.runners.finish("scope", "b")
            await self.waiters("answer", 1)
            self.runners.finish("conversation_plan", "a")
            # Either independent runner may start first.
            actual = {
                await asyncio.wait_for(self.runners.starts.get(), 2)
                for _ in range(2)
            }
            self.assertEqual(
                {("conversation_plan", "b"), ("rerank", "a")}, actual
            )
            self.runners.finish("rerank", "a")
        self.runners.finish("conversation_plan", "b")
        await self.runners.started("rerank", "b")
        self.runners.finish("rerank", "b")
        await asyncio.wait_for(asyncio.gather(a, b), 2)
        self.assertEqual(0, line.used)

    async def test_answer_queue_rotates_networks_and_serves_old_waiters(self):
        tasks = [self.launch("conversation_plan", "active")]
        await self.runners.started("conversation_plan", "active")
        waiting = (
            ("conversation_plan", "same-first", "net-a"),
            ("conversation_plan", "same-later", "net-a"),
            ("conversation_overview", "summary", "net-b"),
            ("conversation_translate", "private", None),
            ("conversation_translate", "third-net", "net-c"),
        )
        for count, (operation, caller, network) in enumerate(waiting, 1):
            tasks.append(self.launch(operation, caller, network))
            await self.waiters("answer", count)
        self.runners.finish("conversation_plan", "active")
        for operation, caller in (
            ("conversation_translate", "private"),
            ("conversation_overview", "summary"),
            ("conversation_plan", "same-first"),
            ("conversation_translate", "third-net"),
            ("conversation_plan", "same-later"),
        ):
            await self.runners.started(operation, caller)
            self.runners.finish(operation, caller)
        await asyncio.wait_for(asyncio.gather(*tasks), 2)

    async def test_readiness_priority_alternates_when_probes_keep_arriving(
        self,
    ):
        active = self.launch("retrieve", "active")
        await self.runners.started("retrieve", "active")
        user = self.launch("retrieve", "user")
        await self.waiters("embedding", 1)
        probe = self.launch("ready", "priority")
        await self.waiters("embedding", 1, priority=True)
        self.runners.finish("retrieve", "active")
        await self.runners.started("ready", "priority")
        another = self.launch("ready", "another")
        self.runners.finish("ready", "priority")
        await self.runners.started("retrieve", "user")
        self.runners.finish("retrieve", "user")
        await self.runners.started("ready", "another")
        self.runners.finish("ready", "another")
        await asyncio.wait_for(asyncio.gather(active, probe, user, another), 2)

    async def test_cancel_waiter_and_hold_running_slot_through_completion(
        self,
    ):
        self.backend = FakeRunnerBackend(
            turn_slots=2, scope_slots=1, answer_slots=1
        )
        active = self.launch("rerank", "active")
        await self.runners.started("rerank", "active")
        leaving = self.launch("rerank", "leaving")
        await self.waiters("rerank", 1)
        leaving.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await leaving
        await self.waiters("rerank", 0)
        active.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await active
        self.assertTrue(self.runners.cancelled.is_set())
        following = self.launch("rerank", "next")
        await self.waiters("rerank", 1)
        self.assertTrue(self.runners.starts.empty())
        self.runners.finish("rerank", "active")
        await self.runners.started("rerank", "next")
        self.runners.finish("rerank", "next")
        await following

    async def test_readiness_answers_while_a_timed_out_model_holds_its_slot(
        self,
    ):
        # One occupied worker makes a shared executor observable. The probe
        # uses embedding while the late answer still owns the answer slot.
        pool = ThreadPoolExecutor(max_workers=1)
        self.addCleanup(pool.shutdown)
        self.enterContext(patch.object(self.backend, "_executor", pool))
        self.runners.add(("ready", "probe"))
        self.runners.finish("ready", "probe")

        await self.expire_connected_call()

        slot = self.backend.model_slots._slots["answer"]
        self.assertEqual(1, slot._active)
        self.assertEqual(
            {"ready": True, "documents": 1},
            await BackendReadiness(self.backend).check(),
        )
        await self.runners.started("ready", "probe")
        self.assertEqual(1, slot._active)
        self.runners.finish("conversation_plan", "late")
        await self.until(lambda: slot._active == 0)

    async def expire_connected_call(self):
        def connected():
            return self.runners.started("conversation_plan", "late")

        with (
            patch.object(backend_module, "asyncio", expire_after(connected)),
            self.assertRaises(BackendTimeout),
        ):
            await self.launch("conversation_plan", "late")

    async def test_timeout_does_not_release_until_reply_and_error_releases(
        self,
    ):
        self.backend = FakeRunnerBackend(
            turn_slots=2, scope_slots=1, answer_slots=1
        )
        await self.expire_connected_call()
        with (
            patch.object(
                backend_module,
                "asyncio",
                expire_after(lambda: self.waiters("answer", 1)),
            ),
            self.assertRaises(BackendTimeout),
        ):
            await self.launch("conversation_overview", "queued-timeout")
        failure = self.launch("conversation_translate", "error")
        self.runners.errors.add(("conversation_translate", "error"))
        await self.waiters("answer", 1)
        self.assertTrue(self.runners.starts.empty())
        self.runners.finish("conversation_plan", "late")
        await self.runners.started("conversation_translate", "error")
        self.runners.finish("conversation_translate", "error")
        with self.assertRaises(BackendFailure):
            await failure
        success = self.launch("conversation_overview", "success")
        await self.runners.started("conversation_overview", "success")
        self.runners.finish("conversation_overview", "success")
        await success

    async def test_two_answer_slots_share_capacity_across_operations(self):
        self.backend = FakeRunnerBackend(
            scope_slots=1,
            answer_slots=2,
        )
        plan = self.launch("conversation_plan", "plan")
        await self.runners.started("conversation_plan", "plan")
        overview = self.launch("conversation_overview", "summary")
        await self.runners.started("conversation_overview", "summary")
        retry = self.launch("conversation_plan", "retry")
        await self.waiters("answer", 1)
        self.assertTrue(self.runners.starts.empty())
        self.runners.finish("conversation_plan", "plan")
        await self.runners.started("conversation_plan", "retry")
        self.runners.finish_all()
        await asyncio.wait_for(asyncio.gather(plan, overview, retry), 2)
        totals = self.calls.snapshot()["answer"]
        self.assertEqual(3, totals["attempts"])
        self.assertIsNotNone(totals["queue_ms"])
        self.assertIsNotNone(totals["service_ms"])

    def test_a_failed_wait_counts_without_inventing_service_time(self):
        slots = ModelSlots()
        request = HTTPRequest("POST", "http://scope.test/", (), b"{}")
        deadline = CallDeadline(5)
        with (
            model_caller(None, self.calls),
            patch.object(
                slots._slots["scope"], "claim", side_effect=BackendTimeout
            ),
            patch("depositarai.api.shared.model_slots.time") as clock,
        ):
            clock.monotonic.side_effect = [1, 1.125]
            with self.assertRaises(BackendTimeout):
                slots.exchange(
                    "scope",
                    request,
                    timeout=2,
                    max_bytes=32,
                    deadline=deadline,
                )
        self.assertEqual(
            self.calls.snapshot()["scope"],
            {"attempts": 1, "queue_ms": 125, "service_ms": None},
        )

    def test_two_plans_add_only_their_own_wait_and_service(self):
        slots = ModelSlots()
        request = HTTPRequest("POST", "http://answer.test/", (), b"{}")
        deadline = CallDeadline(5)
        with (
            model_caller(None, self.calls),
            patch("depositarai.api.shared.model_slots._exchange"),
            patch("depositarai.api.shared.model_slots.time") as clock,
        ):
            clock.monotonic.side_effect = [1, 1.1, 1.25, 2, 3, 3.1, 3.5, 4.5]
            for reason in (None, "unreadable reply"):
                with planner_attempt(reason):
                    slots.exchange(
                        "answer",
                        request,
                        timeout=2,
                        max_bytes=32,
                        deadline=deadline,
                    )
        self.assertEqual(
            {"planner": {"attempts": 2, "queue_ms": 750, "service_ms": 1750}},
            self.calls.snapshot(),
        )

    def test_missing_planner_measurements_stay_unknown(self):
        with model_caller(None, self.calls):
            with planner_attempt(None):
                self.calls.finish("planner", 2, 5)
            with planner_attempt("unreadable reply"):
                pass
        self.assertEqual(
            self.calls.snapshot()["planner"],
            {"attempts": 2, "queue_ms": None, "service_ms": None},
        )

    async def test_overlapping_turns_get_five_more_seconds_to_drain(self):
        request = HTTPRequest("POST", "http://scope.test/", (), b"{}")
        reply = HTTPResponse(200, (), b'{"done":true}', request.url)
        for turns, seconds in ((1, 3), (2, 8)):
            transport = Mock()
            transport.return_value.send.return_value = reply
            with (
                self.subTest(turns=turns),
                patch.multiple(
                    "depositarai.api.shared.model_slots",
                    UrllibTransport=transport,
                    time=SimpleNamespace(monotonic=lambda: 100.0),
                ),
            ):
                ModelSlots(turns=turns).exchange(
                    "scope",
                    request,
                    timeout=3,
                    max_bytes=4096,
                    deadline=CallDeadline(float("inf")),
                )
                transport.return_value.send.assert_called_once_with(
                    request, timeout=seconds, max_bytes=4096
                )

    async def test_an_adapter_cannot_wait_for_a_second_model_while_holding_one(
        self,
    ):
        token = held_model.set("answer")
        try:
            with self.assertRaises(BackendFailure):
                await self.launch("scope", "nested")
        finally:
            held_model.reset(token)
        self.assertTrue(self.runners.starts.empty())

    async def test_default_turn_is_admitted_after_unconfirmed_timeout(self):
        turns = FairQueue(private_reserve=1)
        # A caller that cancels first silences this warning. Make the
        # transport time out after connecting, before the caller leaves.
        self.runners.timed_out.add(("conversation_overview", "timed-out"))
        with self.assertLogs(
            "depositarai.api.shared.model_slots", level="WARNING"
        ) as events:
            async with turns.claim("first", "net-a"):
                # The transport raises on connection. Let it report its
                # timeout before inspecting the recorded start.
                with self.assertRaises(BackendTimeout):
                    await self.launch("conversation_overview", "timed-out")
                await self.runners.started(
                    "conversation_overview", "timed-out"
                )
            async with turns.claim("second", "net-b"):
                following = self.launch("conversation_plan", "next", "net-b")
                await self.runners.started("conversation_plan", "next")
                self.runners.finish("conversation_plan", "next")
                self.assertEqual({"done": True}, await following)
        self.assertEqual(
            json.loads(events.records[0].getMessage())["hold_seconds"], 0
        )

    async def test_unconfirmed_exchange_holds_one_slot_until_expiry(self):
        self.backend = FakeRunnerBackend(scope_slots=1, answer_slots=2)
        self.enterContext(
            patch(
                "depositarai.api.shared.model_slots.UNCONFIRMED_OVERHEAD_SECONDS",
                0,
            )
        )
        self.enterContext(
            patch(
                "depositarai.api.shared.model_slots.MIN_GENERATION_TOKENS_PER_SECOND",
                2048,
            )
        )
        failed = self.launch("conversation_overview", "lost")
        await self.runners.started("conversation_overview", "lost")
        self.runners.lost.add(("conversation_overview", "lost"))
        with self.assertLogs(
            "depositarai.api.shared.model_slots", level="WARNING"
        ) as events:
            self.runners.finish("conversation_overview", "lost")
            with self.assertRaises(BackendFailure):
                await failed
        available = self.launch("conversation_plan", "available")
        await self.runners.started("conversation_plan", "available")
        following = self.launch("conversation_translate", "waiting")
        await self.waiters("answer", 1)
        self.assertTrue(self.runners.starts.empty())
        # The other request remains active when the held slot expires.
        await self.runners.started("conversation_translate", "waiting")
        self.runners.finish_all()
        await asyncio.gather(available, following)
        self.assertEqual(
            json.loads(events.records[0].getMessage())["hold_seconds"], 1
        )

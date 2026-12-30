"""Internal-only, bounded HTTP adapter. No credentials, URLs, tools or
generation.

Releases running side by side share a FIFO inference slot. Queueing and
inference count against each request's deadline. An expired or disconnected
request can hold the slot only until its current micro-batch returns. A
process watchdog remains in place for work that is stuck.
"""

# The request handler names the type of its own server.
# pyright: reportIncompatibleVariableOverride=false

import json
import os
import select
import signal
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from socket import socket
from socket import timeout as SocketTimeout
from typing import Any

from depositarai.serialization import strict_json

from .contract import (
    DEADLINE_HEADER,
    LOCK_WAIT_S,
    MAX_REQUEST_BYTES,
    METRICS_HEADER,
    MODEL_DIGEST_HEADER,
    MODEL_DIGESTS,
    MODEL_REVISION,
    PRECISION,
    PROMPT_DIGEST_HEADER,
    PROMPT_SHA256,
    REQUEST_DEADLINE_S,
    validate_order,
    validate_request,
)
from .model import Ranker, batch_metrics


class SlotBusyError(Exception):
    """The initial slot wait elapsed before any scoring began."""


class InferenceSlot:
    """Hand the single slot to waiting micro-batches in arrival order."""

    def __init__(self):
        self._changed = threading.Condition()
        self._waiting = deque()
        self._held = False

    def acquire(
        self,
        *,
        deadline: float | None = None,
        cancelled: Callable[[], bool] | None = None,
    ):
        turn = object()
        with self._changed:
            self._waiting.append(turn)
            try:
                return self._wait(turn, deadline, cancelled)
            finally:
                self._waiting.remove(turn)
                self._changed.notify_all()

    def _wait(
        self,
        turn: object,
        deadline: float | None,
        cancelled: Callable[[], bool] | None,
    ):
        while True:
            if cancelled is not None and cancelled():
                raise TimeoutError("ranking cancelled")
            left = None if deadline is None else deadline - time.monotonic()
            if left is not None and left <= 0:
                return False
            if self._waiting[0] is turn and not self._held:
                self._held = True
                return True
            # Closing a socket cannot signal this condition. Check for it
            # even when the current forward has yet to return.
            if cancelled is not None:
                left = 0.02 if left is None else min(left, 0.02)
            self._changed.wait(left)

    def release(self):
        with self._changed:
            self._held = False
            self._changed.notify_all()

    def locked(self):
        with self._changed:
            return self._held

    __enter__ = acquire

    def __exit__(self, *_exception: object):
        self.release()


class Server(ThreadingHTTPServer):
    daemon_threads = False  # The end waits for the replies under way.
    request_queue_size = 4
    lock_wait = LOCK_WAIT_S

    def __init__(self, address: tuple[str, int], ranker: Ranker):
        self.ranker = ranker
        self.slots = threading.BoundedSemaphore(4)
        self.inference = InferenceSlot()
        super().__init__(address, Handler)

    def process_request(
        self, request: socket | tuple[bytes, socket], client_address: Any
    ):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(
        self, request: socket | tuple[bytes, socket], client_address: Any
    ):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(
        self, request: socket | tuple[bytes, socket], client_address: Any
    ):
        pass  # Never log request data or exception details.


class Handler(BaseHTTPRequestHandler):
    server: Server
    protocol_version = "HTTP/1.0"
    server_version = "PrivateRanker"
    sys_version = ""

    def setup(self):
        super().setup()
        self.connection.settimeout(3)

    def log_message(self, format: str, *args: object):
        pass

    def send_error(
        self, code: int, message: str | None = None, explain: str | None = None
    ):
        self.reply(code, {"error": "invalid_request"})

    def reply(
        self,
        status: int,
        value: dict[str, Any],
        *,
        ranking: bool = False,
        metrics: list[list[int]] | None = None,
    ):
        body = json.dumps(value, allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        if ranking:
            self.send_header(MODEL_DIGEST_HEADER, MODEL_DIGESTS[PRECISION])
            self.send_header(PROMPT_DIGEST_HEADER, PROMPT_SHA256)
        if metrics:
            self.send_header(METRICS_HEADER, json.dumps(metrics))
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def do_GET(self):
        if self.path != "/healthz":
            return self.reply(404, {"error": "not_found"})
        self.reply(200, {"ready": True, "model_revision": MODEL_REVISION})
        return None

    def _request_length(self):
        lengths = self.headers.get_all("Content-Length", [])
        if (
            len(lengths) != 1
            or not lengths[0].isascii()
            or not lengths[0].isdecimal()
            or len(lengths[0]) > 8
            or not 1 <= int(lengths[0]) <= MAX_REQUEST_BYTES
            or self.headers.get_all("Content-Type", []) != ["application/json"]
            or "Transfer-Encoding" in self.headers
            or "Content-Encoding" in self.headers
        ):
            raise ValueError("invalid request headers")
        return int(lengths[0])

    def _deadline(self):
        cap = time.monotonic() + REQUEST_DEADLINE_S
        values = self.headers.get_all(DEADLINE_HEADER, [])
        if not values:
            return cap
        (value,) = values
        if (
            not 1 <= len(value) <= 16
            or not value.isascii()
            or not value.isdecimal()
        ):
            raise ValueError("invalid ranking deadline")
        return min(cap, int(value) / 1000)

    def _read_request(self, length: int, deadline: float):
        body = bytearray()
        while len(body) < length:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError("ranking deadline")
            self.connection.settimeout(min(3, left))
            part = self.rfile.read1(length - len(body))
            if not part:
                raise ValueError("incomplete body")
            body.extend(part)
        return validate_request(strict_json(bytes(body)))

    def do_POST(self):
        if self.path != "/rerank":
            return self.reply(404, {"error": "not_found"})
        try:
            deadline = self._deadline()
            query, passages = self._read_request(
                self._request_length(), deadline
            )
        except (TimeoutError, SocketTimeout):
            return self.reply(504, {"error": "timeout"})
        except (ValueError, UnicodeError, RecursionError, OSError):
            return self.reply(400, {"error": "invalid_request"})
        metrics: list[list[int]] = []
        token = batch_metrics.set(metrics)
        try:
            status, value = self._rank_before(query, passages, deadline)
        finally:
            batch_metrics.reset(token)
        self.reply(status, value, ranking=status == 200, metrics=metrics)
        return None

    def _rank_before(self, query: str, passages: list[str], deadline: float):
        started = False

        @contextmanager
        def batch_slot(expires: float):
            nonlocal started
            with self._claim_batch(expires, first=not started):
                started = True
                yield

        try:
            value = self.server.ranker.rank(
                query, passages, deadline=deadline, batch_slot=batch_slot
            )
            validate_order(value, len(passages))
            self._require_active(deadline)
        except SlotBusyError:
            return 503, {"error": "busy"}
        except TimeoutError:
            return 504, {"error": "timeout"}
        except Exception:  # noqa: BLE001
            # Return fixed HTTP status and body for unexpected model failures.
            return 503, {"error": "ranking_unavailable"}
        return 200, value

    def _disconnected(self):
        poll = select.poll()
        # The internal client keeps the full-duplex connection open for
        # the reply. A read-side EOF therefore signals cancellation.
        poll.register(self.connection, select.POLLRDHUP)
        return bool(poll.poll(0))

    def _require_active(self, deadline: float):
        if time.monotonic() >= deadline or self._disconnected():
            raise TimeoutError("ranking expired or cancelled")

    @contextmanager
    def _claim_batch(self, deadline: float, *, first: bool):
        self._require_active(deadline)
        wait_until = (
            min(deadline, time.monotonic() + self.server.lock_wait)
            if first
            else deadline
        )
        slot = self.server.inference
        if not slot.acquire(deadline=wait_until, cancelled=self._disconnected):
            self._require_active(deadline)
            raise SlotBusyError
        try:
            self._require_active(deadline)
            # Keep ownership until this micro-batch has unwound. A forward
            # cannot safely be interrupted.
            watchdog = threading.Timer(
                REQUEST_DEADLINE_S + 1, os._exit, args=(70,)
            )
            watchdog.daemon = True
            watchdog.start()
            try:
                yield
            finally:
                watchdog.cancel()
        finally:
            slot.release()


def main():
    # The first process of a container gets no signal without a handler. Then
    # Kubernetes waits for 30 seconds before it can start the next version.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit())
    with Server(("0.0.0.0", 8001), Ranker("/model")) as server:
        server.serve_forever(poll_interval=0.5)


if __name__ == "__main__":
    main()

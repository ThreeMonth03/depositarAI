"""Record what a model answers one version of the search, for another one.

A model can answer the same request in another way each time. So a second
version is only comparable if it gets the replies that the first one got. The
steps are in docs/development/OUR_SITE.md#compare-two-embedding-models.
"""

import argparse
import json
import sys
from base64 import b64decode, b64encode
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from concurrent.futures import Future
from contextlib import suppress
from dataclasses import replace
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock
from typing import Any, cast

from depositarai import private_io
from depositarai.serialization import compact_json, strict_json
from depositarai.transport.http import (
    HTTPRequest,
    HTTPResponse,
    HTTPTransport,
    UrllibTransport,
)

MAX_BODY = 2 * 1024**2
MAX_FILE = 1024**3
# Longer than any limit of the search API, so that its own limits decide.
TIMEOUT_S = 90
# They belong to one connection, and each side writes its own.
CONNECTION = (
    "connection",
    "content-length",
    "date",
    "host",
    "server",
    "transfer-encoding",
)

Key = tuple[str, str, bytes]
Headers = tuple[tuple[str, str], ...]


def _lasting(headers: Iterable[tuple[str, str]]):
    return tuple(h for h in headers if h[0].lower() not in CONNECTION)


def _kind(path: str, body: bytes):
    """Name a request by the start of its instructions, never its question."""
    try:
        first = json.loads(body)["messages"][0]
        if first["role"] == "system" and isinstance(first["content"], str):
            return f"{path} {' '.join(first['content'].split())[:90]}"
    except (ValueError, LookupError, TypeError):
        pass  # The embedding and the reranker have no instructions.
    return path


class ModelReplay:
    """Give the recorded reply, and ask the model only for a new request."""

    def __init__(
        self,
        model: str | None = None,
        transport: HTTPTransport | None = None,
        replies: Mapping[Key, HTTPResponse] | None = None,
    ):
        self.model = model
        self.transport = transport or UrllibTransport()
        self.lock = Lock()
        self.calls: dict[Key, Future[HTTPResponse]] = {}
        for key, reply in (replies or {}).items():
            self.calls[key] = Future()
            self.calls[key].set_result(reply)
        self.counts = Counter(new=0, replayed=0, failed=0)
        self.new_by_kind: Counter[str] = Counter()

    def ask(self, key: Key, headers: Headers = ()):
        with self.lock:
            first = key not in self.calls
            if first:
                kind = _kind(*key[1:])
                self.counts["new"] += 1
                self.new_by_kind[kind] += 1
                self.calls[key] = Future()
            call = self.calls[key]
        if first:
            try:
                reply = self._send(key, headers)
            except BaseException as error:
                with self.lock:
                    del self.calls[key]
                call.set_exception(error)
                raise
            call.set_result(reply)
        # The same request at the same time waits here for the one reply.
        reply = call.result()
        with self.lock:
            if reply.status != 200:
                self.counts["failed"] += 1
                if first:
                    del self.calls[key]
            elif not first:
                self.counts["replayed"] += 1
        return reply

    def _send(self, key: Key, headers: Headers):
        method, path, body = key
        if not self.model:
            return HTTPResponse(409, (), b"", "")
        request = HTTPRequest(method, self.model + path, headers, body or None)
        try:
            reply = self.transport.send(
                request, timeout=TIMEOUT_S, max_bytes=MAX_BODY
            )
        except (OSError, ValueError, HTTPException):
            return HTTPResponse(502, (), b"", "")
        return replace(reply, headers=_lasting(reply.headers))

    def report(self):
        return {**self.counts, "new_by_kind": self.new_by_kind}


def encode(replay: ModelReplay):
    rows: list[Sequence[Any]] = []
    for (method, path, body), call in replay.calls.items():
        reply = call.result()
        asked, answered = (
            b64encode(raw).decode() for raw in (body, reply.body)
        )
        rows.append((method, path, asked, reply.headers, answered))
    return compact_json(rows)


def decode(raw: bytes):
    """Read the replies of a complete recording."""
    replies: dict[Key, HTTPResponse] = {}
    for method, path, asked, headers, answered in strict_json(raw):
        reply = HTTPResponse(
            200,
            tuple((name, value) for name, value in headers),
            b64decode(answered, validate=True),
            "",
        )
        key = method, path, b64decode(asked, validate=True)
        if key in replies:
            raise ValueError("a request is there twice")
        replies[key] = reply
    return replies


class Server(ThreadingHTTPServer):
    daemon_threads = False  # The end waits for the replies under way.

    def __init__(self, port: int, replay: ModelReplay):
        self.replay = replay
        super().__init__(("127.0.0.1", port), Handler)


class Handler(BaseHTTPRequestHandler):
    timeout = TIMEOUT_S

    def do_POST(self):
        size = int(self.headers.get("Content-Length", 0))
        key = self.command, self.path, self.rfile.read(size)
        replay = cast(Server, self.server).replay
        reply = replay.ask(key, _lasting(self.headers.items()))
        self.send_response(reply.status)
        for name, value in reply.headers:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(reply.body)))
        self.end_headers()
        self.wfile.write(reply.body)

    do_GET = do_POST

    def log_message(self, format: str, *args: Any):
        """Write no line per request."""


def main(argv: Sequence[str] | None = None):
    parser = argparse.ArgumentParser(
        description=(__doc__ or "").split("\n")[0]
    )
    parser.add_argument("mode", choices=("record", "replay"))
    parser.add_argument("file", type=Path, help="in a folder with mode 0700")
    parser.add_argument(
        "model",
        nargs="?",
        help="address of the model. Without it, replay refuses a new request.",
    )
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args(argv)
    path = args.file.absolute()
    # A folder that others can read has to stop the start, not the end.
    with private_io.opened_directory(path.parent) as folder:
        replies = {}
        if args.mode == "replay":
            raw = private_io.read_file(
                folder, path.name, mode=0o600, max_bytes=MAX_FILE
            )
            try:
                replies = decode(raw)
            except ValueError:
                parser.error(
                    "the recording is damaged, cut off or has a request twice"
                )
        elif not args.model:
            parser.error("record needs the address of the model")
        elif path.exists():
            parser.error("the file exists already")
        model = args.model and args.model.rstrip("/")
        replay = ModelReplay(model, replies=replies)
        with Server(args.port, replay) as server, suppress(KeyboardInterrupt):
            server.serve_forever()
        if args.mode == "record":
            private_io.write_file(
                folder, path.name, encode(replay), max_bytes=MAX_FILE
            )
    print(json.dumps(replay.report(), indent=2))
    return int(replay.counts["failed"] > 0)


if __name__ == "__main__":
    sys.exit(main())

"""Play MCP servers on the loopback address."""

import json
import threading
from http.server import BaseHTTPRequestHandler
from pathlib import Path

from tests.support.loopback import serve_loopback

RECORDED = Path(__file__).parents[1] / "api/shared/fixtures"
# Python adds these to every request.
_ORDINARY = {
    *("accept-encoding", "connection", "content-length", "host"),
    "user-agent",
}


def recorded(revision):
    """Return what a server of the official package has said, in order.

    We asked an invented server for places, once with version 2.4.1 of the
    package ``mcp`` (2026) and once with version 1.25.0 (2025). Only the names
    of the sessions are new.
    """
    lines = (RECORDED / f"mcp-{revision}.jsonl").read_text().splitlines()
    return [json.loads(line) for line in lines]


def reply(value, status=200, **headers):
    """:param value: JSON data, or the text itself."""
    body = value if isinstance(value, str) else json.dumps(value)
    return {"status": status, "headers": headers, "body": body}


def result(value):
    return reply({"jsonrpc": "2.0", "id": 1, "result": value})


def play(*replies):
    """Give each request the next of these replies.

    One that is ``None`` ends the connection without a word. With ``open``, the
    connection stays open for so many seconds after the reply. Then the
    request gets the entry ``closed``.

    :return: the address, the requests so far, and how to stop the server.
    """
    got, left, stopped = [], list(replies), threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            size = int(self.headers.get("Content-Length", 0))
            given = {name.lower(): v for name, v in self.headers.items()}
            request = {
                "verb": self.command,
                "headers": {
                    name: value
                    for name, value in given.items()
                    if name not in _ORDINARY
                },
                "body": json.loads(self.rfile.read(size) or "null"),
            }
            got.append(request)
            answer = left.pop(0)
            if answer is None:
                return
            self.send_response(answer["status"])
            for name, value in answer["headers"].items():
                self.send_header(name.replace("_", "-"), value)
            self.end_headers()
            self.wfile.write(answer["body"].encode())
            self.wfile.flush()
            if "open" in answer:
                stopped.wait(answer["open"])
                request["closed"] = True

        do_DELETE = do_POST

        def log_message(self, *_):
            """Say nothing."""

    server, stop = serve_loopback(Handler)

    def end():
        stopped.set()
        stop()

    return f"http://127.0.0.1:{server.server_port}/mcp", got, end

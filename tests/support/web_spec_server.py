"""Serve the built website with example data, for browser specs and by hand.

This process does the work of nginx, the website and the search API. It sends
the response headers of the nginx configuration, so the browser enforces the
same content security policy.
"""

import asyncio
import mimetypes
import re
import socket
import sys

import uvicorn

from depositarai.operations.shared.paths import repository_root
from tests.support import web_fixture

ROOT = repository_root()
DIST = ROOT / "web/dist"
NGINX = ROOT / "deploy/config/web-nginx/website-server.conf"
BACKEND_PATHS = (
    "/api/",
    "/dataset/",
    "/healthz",
    "/source",
    "/trace-policy.json",
)


def nginx_headers():
    """Read the fixed headers that nginx adds to every reply."""
    lines = re.findall(
        r'^add_header (\S+) "(.+)" always;$', NGINX.read_text(), re.M
    )
    return [
        (
            name.lower().encode(),
            value.replace("$page_scripts", "'self'").encode(),
        )
        for name, value in lines
    ]


def with_headers(send, headers):
    """Give each reply these headers instead of its own ones."""
    replaced = {name for name, _ in headers}

    async def send_with_headers(message):
        if message["type"] == "http.response.start":
            kept = [h for h in message["headers"] if h[0] not in replaced]
            message["headers"] = kept + headers
        await send(message)

    return send_with_headers


def static_reply(files, method, path):
    """Return the status and file for a request handled before the server."""
    if path not in files:
        return 404, DIST / "404.html"
    if method not in {"GET", "HEAD"}:
        return 405, DIST / "404.html"
    return 200, files[path]


async def slot_control(slot: web_fixture.SearchSlot, method: str, path: str):
    """Wait for admission or release the holder on the fixture loop."""
    if method == "GET" and path == "/__fixture/slot/started":
        try:
            async with asyncio.timeout(10):
                await slot.started.wait()
        except TimeoutError:
            return 408
    elif method == "POST" and path == "/__fixture/slot/release":
        if slot.started.is_set():
            slot.release.set()
    else:
        return 404
    return 204


def site(backend, slot: web_fixture.SearchSlot | None = None):
    """Serve build files and forward requests to the website server."""
    files = {
        f"/{path.relative_to(DIST)}": path
        for path in DIST.rglob("*")
        if path.is_file()
    }
    files |= dict.fromkeys(("/", "/help", "/privacy"), DIST / "index.html")
    fixed = nginx_headers()

    async def app(scope, receive, send):
        path = scope.get("path", "")
        cache = b"no-store"
        if path in files and path.startswith("/assets/"):
            cache = b"public, max-age=31536000, immutable"
        send = with_headers(send, [*fixed, (b"cache-control", cache)])
        if scope["type"] == "lifespan" or path.startswith(BACKEND_PATHS):
            await backend(scope, receive, send)
            return
        if slot and path.startswith("/__fixture/slot/"):
            status = await slot_control(slot, scope["method"], path)
            await send(
                {
                    "type": "http.response.start",
                    "status": status,
                    "headers": [],
                }
            )
            await send({"type": "http.response.body", "body": b""})
            return
        status, file = static_reply(files, scope["method"], path)
        kind = mimetypes.guess_type(file)[0] or "application/octet-stream"
        headers = [(b"content-type", kind.encode())]
        if status == 405:
            headers.append((b"allow", b"GET, HEAD"))
        start = {
            "type": "http.response.start",
            "status": status,
            "headers": headers,
        }
        await send(start)
        await send({"type": "http.response.body", "body": file.read_bytes()})

    return app


async def main():
    # Both ports stay open from here on, so no other program can take them.
    listeners = [socket.create_server(("127.0.0.1", 0)) for _ in range(2)]
    api, origin = (
        f"http://127.0.0.1:{listener.getsockname()[1]}"
        for listener in listeners
    )
    slot = web_fixture.SearchSlot()
    apps = [
        web_fixture.conversation(slot),
        site(web_fixture.website(origin, api), slot),
    ]
    servers = [
        uvicorn.Server(
            uvicorn.Config(app, access_log=False, log_level="warning")
        )
        for app in apps
    ]
    tasks = [
        asyncio.create_task(server.serve(sockets=[listener]))
        for server, listener in zip(servers, listeners, strict=True)
    ]
    while not all(server.started for server in servers):
        if any(task.done() for task in tasks):
            return 1
        await asyncio.sleep(0.05)
    print(f"Listening on {origin}", flush=True)
    await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

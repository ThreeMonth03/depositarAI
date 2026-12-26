"""Bind model requests to reviewed peers without changing caller deadlines.

Only explicit production residency rewrites keep_alive. Readiness requests keep
their original request bytes; model identity and prompt policy stay in
adapters.
"""

import dataclasses
import json
import urllib.parse
from collections.abc import Callable
from functools import partial

from depositarai.model_policy import MAX_REQUEST_BYTES, OLLAMA_BASE_URL
from depositarai.serialization import strict_json
from depositarai.transport.http import (
    HTTPRequest,
    HTTPResponse,
    HTTPTransport,
    UrllibTransport,
)

from .backend_contract import current_deadline
from .model_service import ModelService
from .model_slots import send_model
from .service_address import service_address
from .setup_errors import noted


class ModelTransport:
    """Send each role's Ollama requests to its configured model service.

    Use Ollama directly for a model checked by digest. For a named model,
    translate the chat request and reply to and from the OpenAI protocol.
    """

    def __init__(
        self,
        role: str,
        *,
        keep_alive: int | None = None,
        service: ModelService | None = None,
        transport: HTTPTransport | None = None,
        on_send: Callable[[bytes], None] | None = None,
    ):
        if role not in {"scope", "answer", "summary"}:
            raise ValueError("invalid model role")
        if keep_alive is not None and (
            type(keep_alive) is not int or keep_alive != -1
        ):
            raise ValueError("invalid model residency policy")
        # Readiness transports retain their original request bytes.
        # Only an explicit production factory opts into dedicated residency.
        self.keep_alive = keep_alive
        self.service = service or ModelService.from_environment(role)
        if role == "summary" and not self.service.address:
            # Without a model of its own, the answer model writes it.
            role = "answer"
            self.service = ModelService.from_environment(role)
        self.role = role
        self.origin = self.service.address or service_address(
            role + "-model", 11434
        )
        self.transport = transport or UrllibTransport()
        self.on_send = on_send

    @property
    def pinned(self):
        """Whether the adapter checks the model's digest on Ollama."""
        return not self.service.model

    def send(self, request: HTTPRequest, *, timeout: float, max_bytes: int):
        parsed = urllib.parse.urlsplit(request.url)
        if (
            request.url != OLLAMA_BASE_URL + parsed.path
            or parsed.query
            or parsed.fragment
            or (request.method, parsed.path)
            not in {("GET", "/api/tags"), ("POST", "/api/chat")}
        ):
            raise ValueError("unapproved model operation")
        if not self.pinned:
            return self._ask_service(request, timeout, max_bytes)
        body = request.body
        if self.keep_alive == -1 and request.method == "POST":
            body = _resident(body)
        upstream = dataclasses.replace(
            request, url=self.origin + parsed.path, body=body
        )
        if request.method == "POST":
            # Count the final body only after admission to the model slot.
            before = None
            if self.on_send is not None and body is not None:
                before = partial(self.on_send, body)
            result = send_model(
                self.role,
                self.transport,
                upstream,
                timeout=timeout,
                max_bytes=max_bytes,
                before=before,
            )
        else:
            deadline = current_deadline.get()
            transport = self.transport
            if deadline is not None:
                timeout = min(timeout, deadline.remaining())
                transport = UrllibTransport(on_connect=deadline.bind_socket)
            result = transport.send(
                upstream, timeout=timeout, max_bytes=max_bytes
            )
        if result.url != upstream.url:
            raise ValueError("model redirect refused")
        return HTTPResponse(
            result.status, result.headers, result.body, request.url
        )

    def _ask_service(
        self, request: HTTPRequest, timeout: float, max_bytes: int
    ):
        """Ask once. Another try could use up the quota of the operator."""
        if request.method != "POST" or request.body is None:
            raise ValueError("unapproved model operation")
        asked = strict_json(request.body)
        with noted(f"{self.role} model"):
            upstream = self.service.request(asked)
            response = send_model(
                self.role,
                self.transport,
                upstream,
                timeout=timeout,
                max_bytes=max_bytes,
                # Another call may have got the pause while this one waited.
                before=self.service.check_pause,
                after=self.service.note_pause,
            )
            body = self.service.reply(asked, response)
        headers = (("Content-Type", "application/json"),)
        return HTTPResponse(200, headers, body, request.url)


def _resident(body: bytes | None):
    """Ask Ollama to keep the model in memory after this request."""
    if not isinstance(body, bytes) or len(body) > MAX_REQUEST_BYTES:
        raise ValueError("invalid model request size")
    payload = strict_json(body)
    if type(payload) is not dict:
        raise ValueError("invalid model request shape")
    payload["keep_alive"] = -1
    body = json.dumps(
        payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    ).encode()
    if len(body) > MAX_REQUEST_BYTES:
        raise ValueError("invalid model request size")
    return body

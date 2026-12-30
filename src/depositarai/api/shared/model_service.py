"""Ask a model that answers elsewhere, in the format of the OpenAI API.

Our callers write the format of Ollama. Here a request turns into the other
format and its reply turns back, so no caller has to know the service.
"""

import json
import math
import os
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC
from email.utils import parsedate_to_datetime
from functools import partial
from pathlib import Path
from threading import Lock
from typing import Any

from depositarai.model_policy import MAX_REQUEST_BYTES
from depositarai.ollama import MAX_VISIBLE_CHARS
from depositarai.secrets import SERVICE_KEY, read_secret
from depositarai.serialization import strict_json
from depositarai.transport.http import ADDRESS, HTTPRequest, HTTPResponse

from .json_schema import OUTSIDE_SCHEMA, OVER_LIMITS, text_matches
from .setup_errors import SetupError

KEYS = Path("/run/secrets")
# Hidden reasoning counts against this limit, also before a one-word answer.
# Some models always think first and ignore our effort, so it is twice that of
# our own model.
MAX_COMPLETION_TOKENS = 4096
# The form of each setting, and how to say it.
_SETTINGS = {
    "ollama": {
        "ADDRESS": (
            f"({ADDRESS})?",
            "an address like http://ollama.test:11434",
        ),
        "MODEL": ("", "nothing, because Ollama runs our own model"),
        "EFFORT": ("", "nothing, because our own model has its own"),
        "TEMPERATURE": ("", "nothing, because our own model has its own"),
    },
    "openai": {
        "ADDRESS": (
            ADDRESS,
            "an address like https://models.test/v1, without a key",
        ),
        "MODEL": (r"[\w.:/@-]{1,200}", "the name that the service gives it"),
        "EFFORT": (r"[a-z]{0,20}", "a word like low, or nothing"),
        "TEMPERATURE": ("(none)?", "none, or nothing for 0"),
    },
}
# Some services count refused requests too, so we wait as long as they say.
MAX_PAUSE_SECONDS = 3600
# The keywords of JSON Schema that no service in our guide refuses.
_KEYWORDS = ("type", "description", "enum")
# The description says these in words, and the check of the reply uses them.
_LIMITS = (
    "minLength",
    "maxLength",
    "minItems",
    "maxItems",
    "minimum",
    "maximum",
)
# A service gets a range with fewer values as a list of them.
_LONG_RANGE = 100
WRONG_FORM = "the reply doesn't follow the JSON schema"
_pauses: dict[tuple[str, str], tuple[float, str]] = {}
_pause_lock = Lock()
_REFUSALS = {
    400: "refused the model or the form of the request",
    422: "refused the model or the form of the request",
    401: "refused the key",
    403: "refused the key",
    404: "has no such address or model",
    429: "has no quota left",
}


def server(role: str):
    """Return the host and port where a role's model answers.

    It is empty for a model that the chart starts.
    """
    address = os.environ.get(f"SEARCH_API_{role.upper()}_ADDRESS", "")
    parts = re.match(r"(https?)://([^/:]+)(?::0*([0-9]+))?", address.lower())
    if not parts:
        return ""
    scheme, host, port = parts.groups()
    return f"{host}:{port or (443 if scheme == 'https' else 80)}"


def checked_by_answer_model():
    """Whether the answer model checks the messages, without a scope model.

    :raises SetupError: for another value than the chart writes.
    """
    use = os.environ.get("SEARCH_API_SCOPE_USE", "")
    if use not in {"", "answer"}:
        raise SetupError("SEARCH_API_SCOPE_USE: expected answer or nothing")
    return bool(use)


@dataclass(frozen=True)
class ModelService:
    """Where the model of one role answers, from the settings of the chart.

    Without a model name it is our own model on Ollama, whose digest we know.
    """

    address: str = ""
    model: str = ""
    effort: str = ""
    key: str = field(default="", repr=False)
    # "none" leaves it to the service, because some refuse our 0.
    temperature: str = ""
    require_wrapper: bool = False

    @classmethod
    def from_environment(cls, role: str):
        """Read the settings of a role.

        :raises SetupError: naming the wrong one, but not its value.
        """
        prefix = f"SEARCH_API_{role.upper()}_"
        api = os.environ.get(prefix + "API") or "ollama"
        if api not in _SETTINGS:
            raise SetupError(f"{prefix}API: expected ollama or openai")
        values = []
        for name, (form, expected) in _SETTINGS[api].items():
            values.append(os.environ.get(prefix + name, ""))
            if not re.fullmatch(form, values[-1], re.ASCII):
                raise SetupError(f"{prefix}{name}: expected {expected}")
        address, model, effort, temperature = values
        key = read_key(f"{role}_model_key") if api == "openai" else ""
        return cls(address.rstrip("/"), model, effort, key, temperature)

    def pause(self):
        """Return how long the service says to wait, and why."""
        with _pause_lock:
            until, reason = _pauses.get((self.address, self.model), (0, ""))
        return max(0, until - time.monotonic()), reason

    def check_pause(self):
        """Stop a request while the service has said to wait."""
        left, reason = self.pause()
        if left:
            raise SetupError(reason)

    def note_pause(self, response: HTTPResponse):
        """Remember for the next calls that the service says to wait."""
        if response.status != 200:
            reason, wait = _refusal(response)
            if wait:
                _pause(self.address, self.model, wait, reason)

    def request(self, asked: Mapping[str, Any]):
        """Turn a request for Ollama into one for this service.

        :raises SetupError: while the service has said to wait.
        """
        self.check_pause()
        body = {
            "model": self.model,
            # An empty assistant turn makes gpt-oss skip its reasoning on
            # Ollama. Here the effort is the only means.
            "messages": [
                message
                for message in asked["messages"]
                if message["role"] != "assistant"
            ],
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "reply",
                    "strict": True,
                    "schema": _service_form(asked["format"]),
                },
            },
            "max_completion_tokens": MAX_COMPLETION_TOKENS,
        }
        if not self.temperature:
            body["temperature"] = 0
        if self.effort:
            body["reasoning_effort"] = self.effort
        encoded = json.dumps(body, ensure_ascii=False).encode()
        if len(encoded) > MAX_REQUEST_BYTES:
            raise ValueError("invalid model request size")
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            # Some services refuse the default name of Python's client.
            "User-Agent": "depositarAI",
        }
        if self.key:
            headers["Authorization"] = f"Bearer {self.key}"
        return HTTPRequest(
            "POST",
            self.address + "/chat/completions",
            tuple(headers.items()),
            encoded,
        )

    def reply(self, asked: Mapping[str, Any], response: HTTPResponse):
        """Turn the reply of this service into one of Ollama.

        A whole reply that breaks the schema of the request gets a reason
        that says so. Then only a reader that asks for it takes the reply.

        :raises SetupError: for a refusal and for a reply in another format.
            Its text names the cause and quotes nothing, because a service
            may repeat the key.
        """
        if response.status != 200:
            reason, _ = _refusal(response)
            raise SetupError(reason)
        fault = "the service doesn't reply in the OpenAI format"
        try:
            value = strict_json(response.body)
            [choice] = value["choices"]
            if choice["message"].get("refusal"):
                fault = "the service says that the model refused to answer"
                raise ValueError(fault)
            text = choice["message"]["content"] or ""
            usage = dict(value.get("usage") or {})
            if type(text) is not str:
                raise TypeError("the content is no text")
            reason = choice["finish_reason"]
            # The service is right. Now only the model can be wrong.
            fault = WRONG_FORM
            # Keep the size of an oversized reply visible to the client.
            if "anyOf" in asked["format"] and (
                reason == "stop"
                or (reason == "length" and len(text) <= MAX_VISIBLE_CHARS)
            ):
                # A reply that was cut off has no wrapper to judge.
                text = _unpacked(
                    text, self.require_wrapper and reason == "stop"
                )
            # The client cuts a longer text, so nobody may read it.
            whole = reason == "stop" and len(text) <= MAX_VISIBLE_CHARS
            if whole and text.strip():
                reason = _done_reason(text, asked["format"])
            return json.dumps(
                {
                    "model": asked["model"],
                    "message": {"role": "assistant", "content": text},
                    "done": True,
                    "done_reason": reason,
                    "prompt_eval_count": usage.get("prompt_tokens"),
                    "eval_count": usage.get("completion_tokens"),
                }
            ).encode()
        except (AttributeError, LookupError, TypeError, ValueError):
            raise SetupError(fault) from None


def read_key(name: str):
    """Return the key of a service, or nothing if there is no such file.

    :raises SetupError: naming the file, but not its content.
    """
    file = KEYS / name
    try:
        return read_secret(file, SERVICE_KEY, range(1, 4097))
    except FileNotFoundError:
        # A service in the same cluster may need none.
        return ""
    except ValueError:
        raise SetupError(
            f"{file.name}: expected one line of ASCII without spaces, "
            "readable only for its owner"
        ) from None


def _pause(address: str, model: str, wait: int, reason: str):
    """Keep the latest deadline when several calls were already in flight."""
    key = (address, model)
    until = time.monotonic() + min(wait, MAX_PAUSE_SECONDS)
    with _pause_lock:
        if until > _pauses.get(key, (0, ""))[0]:
            _pauses[key] = (until, reason)


def _refusal(response: HTTPResponse):
    """Return the reason in words and the seconds that we have to wait."""
    reason = _REFUSALS.get(response.status, "failed")
    if response.status in (400, 404) and _missing_model(response.body):
        reason = "has no such model"
    reason = f"the service {reason} (HTTP {response.status})"
    headers = {name.lower(): value for name, value in response.headers}
    wait = _wait(headers.get("retry-after", ""), headers.get("date", ""))
    if wait is None:
        return reason, 0
    return f"{reason} and says to wait {wait} s", wait


def _missing_model(body: bytes):
    """Only a structured error can distinguish a model from a missing URL."""
    try:
        return strict_json(body)["error"]["code"] == "model_not_found"
    except (ValueError, LookupError, TypeError, RecursionError):
        return False


def _wait(value: str, now: str) -> int | None:
    """Convert either form of Retry-After to a delay in seconds.

    :param now: the time of the service, because our clock can be wrong.
    """
    if re.fullmatch("[0-9]{1,7}", value):
        return int(value)
    until = _seconds(value)
    if until is None:
        return None
    started = _seconds(now)
    if started is None:
        started = time.time()
    return max(0, math.ceil(until - started))


def _seconds(date: str) -> float | None:
    try:
        found = parsedate_to_datetime(date)
        if found.tzinfo is None:
            found = found.replace(tzinfo=UTC)
        return found.timestamp()
    except (ValueError, OverflowError, OSError):
        return None


def _done_reason(text: str, schema: Mapping[str, Any]):
    """Return ``stop`` for a good reply, or what is wrong with it."""
    form = _portable(schema, schema.get("$defs", {}), limits=False)
    if not text_matches(text, form):
        return OUTSIDE_SCHEMA
    return "stop" if text_matches(text, schema) else OVER_LIMITS


def _service_form(schema: Mapping[str, Any]):
    """Write a schema without what a service in our guide refuses.

    The strict form of OpenAI wants an object as the root, closed objects and
    each field of an object.
    """
    shared = schema.get("$defs", {})
    if "anyOf" in schema:
        schema = {"type": "object", "properties": {"reply": schema}}
    return _portable(schema, shared)


def _portable(
    node: Mapping[str, Any], shared: Mapping[str, Any], *, limits: bool = True
):
    """Leave out what a service may refuse, and put each reference in place.

    :param limits: whether to say the limits in a way that each service takes.
    """
    inner = partial(_portable, shared=shared, limits=limits)
    if "$ref" in node:
        node = {**shared[node["$ref"].removeprefix("#/$defs/")], **node}
    form = {word: node[word] for word in _KEYWORDS if word in node}
    if options := node.get("anyOf") or node.get("oneOf"):
        # Anthropic refuses a type or fields beside a union.
        form = {word: form[word] for word in form.keys() & {"description"}}
        return form | {"anyOf": [inner(option) for option in options]}
    if "const" in node:
        form["enum"] = [node["const"]]
    if limits:
        form |= _said_limits(node)
    if "items" in node:
        form["items"] = inner(node["items"])
    if node.get("type") == "object":
        fields = node.get("properties", {})
        form["properties"] = {
            name: inner(field) for name, field in fields.items()
        }
        form |= {"required": [*fields], "additionalProperties": False}
    return form


def _said_limits(node: Mapping[str, Any]):
    """List the values of a short range, and say any other limit in words."""
    low, high = node.get("minimum"), node.get("maximum")
    if (
        node.get("type") == "integer"
        and isinstance(low, int)
        and isinstance(high, int)
        and 0 <= high - low < _LONG_RANGE
    ):
        return {"enum": [*range(low, high + 1)]}
    limits = [f"{word} {node[word]}" for word in _LIMITS if word in node]
    if not limits:
        return {}
    text = f"{node.get('description', '')}\nLimits: {', '.join(limits)}"
    return {"description": text.strip()}


def _unpacked(text: str, required: bool):
    """Keep the planner's retry for bad replies during a search."""
    try:
        value = strict_json(text.encode())
    except (ValueError, RecursionError):
        if required:
            raise
        return text
    if type(value) is dict and set(value) == {"reply"}:
        return json.dumps(value["reply"], ensure_ascii=False)
    if required:
        raise ValueError("missing reply wrapper")
    return text

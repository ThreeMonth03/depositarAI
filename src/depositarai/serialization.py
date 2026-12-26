"""Strict JSON decoding shared by HTTP, workers and operator readers.

Byte, nesting and numeric-token limits remain caller policy. This decoder only
accepts UTF-8 JSON, rejecting duplicate keys and non-finite number constants.
It reads no configuration and performs no IO.
"""

import json
from collections.abc import Mapping
from typing import Any


def compact_json(value: Any):
    """Encode the canonical UTF-8 representation, without a line break."""
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def canonical_json(value: Any):
    """Encode the canonical line that private records and digests use."""
    return compact_json(value) + b"\n"


def unique_object(pairs: list[tuple[str, Any]]):
    """Build a JSON object, unless a key repeats."""
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("duplicate JSON key")
    return value


def strict_json(raw: bytes):
    def invalid(_value: str):
        raise ValueError("invalid JSON number")

    return json.loads(
        raw.decode("utf-8"),
        object_pairs_hook=unique_object,
        parse_constant=invalid,
    )


def mutable_json(value: Any) -> Any:
    """Copy sealed JSON into plain dictionaries and lists.

    A sealed catalog document is made of mapping proxies and tuples, so that
    no caller changes it after its digest is checked. The JSON encoder of the
    standard library refuses a mapping proxy.
    """
    if isinstance(value, Mapping):
        return {key: mutable_json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [mutable_json(item) for item in value]
    return value

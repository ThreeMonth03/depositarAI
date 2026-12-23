"""Strict JSON decoding shared by HTTP, workers and operator readers.

Byte, nesting and numeric-token limits remain caller policy. This decoder only
accepts UTF-8 JSON, rejecting duplicate keys and non-finite number constants.
It reads no configuration and performs no IO.
"""

import json


def canonical_json(value):
    """Encode the canonical UTF-8 representation used for digests."""
    return (
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        + "\n"
    ).encode("utf-8")


def unique_object(pairs):
    """Build a JSON object, unless a key repeats."""
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("duplicate JSON key")
    return value


def strict_json(raw: bytes):
    def invalid(_value):
        raise ValueError("invalid JSON number")

    return json.loads(
        raw.decode("utf-8"),
        object_pairs_hook=unique_object,
        parse_constant=invalid,
    )

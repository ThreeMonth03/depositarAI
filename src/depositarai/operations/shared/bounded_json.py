"""Fixed predecoder limits shared by trusted operator transports.

Callers separately bound their response bytes. Limits are not request options:
JSON nesting is at most 64 and a numeric token is at most 64 bytes. In
particular Python 3.9 must not convert a megabyte integer before discovering it
is invalid. Quoted text is excluded from token/nesting checks; the strict
decoder remains responsible for JSON syntax, UTF-8, duplicate keys and invalid
constants.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable
from typing import Any

MAX_DEPTH = 64
MAX_NUMBER_BYTES = 64


class BoundsError(ValueError):
    """No input text, values or credentials in errors."""


# A quoted segment ends at the next unescaped quote or at the end of input;
# an unterminated string is left for the strict decoder to reject.
_QUOTED = re.compile(rb'"[^"\\]*(?:\\[\s\S][^"\\]*)*(?:"|\\?\Z)')
# Numeric-token bytes map to "0" and every other byte to a space, so a too
# long token is a plain substring search.
_NUMBER_MASK = bytes(
    48 if value in b"-+0123456789.eE" else 32 for value in range(256)
)
_LONG_NUMBER = b"0" * (MAX_NUMBER_BYTES + 1)
_NOT_BRACKET = bytes(value for value in range(256) if value not in b"[]{}")
_STEP = {91: 1, 123: 1, 93: -1, 125: -1}
_MIN_FLOAT_ARRAY = 64


def predecode(raw: bytes):
    """Reject deep nesting or long numeric tokens outside quoted text.

    Equivalent to scanning byte by byte, but the scan runs in the regular
    expression engine: catalog responses carrying vectors are megabytes.
    """
    if type(raw) is not bytes:
        raise BoundsError("operator_json_bounds_invalid")
    # Each string becomes one separator, which also ends a numeric token.
    bare = _QUOTED.sub(b" ", raw)
    if _LONG_NUMBER in bare.translate(_NUMBER_MASK):
        raise BoundsError("operator_json_bounds_invalid")
    depth = 0
    for byte in bare.translate(None, _NOT_BRACKET):
        depth += _STEP[byte]
        if not 0 <= depth <= MAX_DEPTH:
            raise BoundsError("operator_json_bounds_invalid")


def decoded_depth(value: Any):
    """Observe depth/finite numbers, stopping above the fixed supported depth.

    Callers map the observed depth to their domain error codes. The supported
    limit is fixed and does not accept a decoder callback.
    """
    return _children_depth((value,), 0)


def _children_depth(items: Iterable[Any], depth: int):
    # Dense vectors contain only float leaves. Check every coordinate with
    # built-in iteration and use the recursive walk for mixed arrays, which
    # can contain nested objects or arrays at any position.
    if (
        type(items) is list
        and len(items) >= _MIN_FLOAT_ARRAY
        and set(map(type, items)) == {float}
    ):
        if not all(map(math.isfinite, items)):
            raise BoundsError("operator_json_bounds_invalid")
        return depth

    observed = depth
    for item in items:
        kind = type(item)
        if kind is list or kind is dict:
            if depth == MAX_DEPTH:
                return depth + 1
            children = item.values() if kind is dict else item
            observed = max(observed, _children_depth(children, depth + 1))
            if observed > MAX_DEPTH:
                return observed
        elif kind is float and not math.isfinite(item):
            raise BoundsError("operator_json_bounds_invalid")
    return observed

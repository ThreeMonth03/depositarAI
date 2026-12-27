"""Strict JSON and immutable wire-value handling for catalog boundaries."""

from __future__ import annotations

import hashlib
import os
import struct
from collections.abc import Mapping
from enum import Enum
from typing import (
    Any,
    NamedTuple,
    Optional,
)

from depositarai.serialization import compact_json, strict_json

from . import embedding
from .errors import BundleError, ProtocolError
from .policy import SHA256_RE

# RFC 1952 extra subfield in the sealed source artifact. Older gzip readers
# skip it, and the manifest's compressed artifact digest covers its bytes.
_EMBEDDING_EXTRA = b"DI"
_EMBEDDING_VERSION = 2
_V1_DIMENSIONS = 768
_V1_QUERY_PREFIX = "task: search result | query: "
_MAX_EMBEDDING_BYTES = 512
_MAX_MANIFEST_LINE_BYTES = 16 * 1024


class EmbeddingIdentity(NamedTuple):
    model: str
    model_digest: str
    input_sha256: str
    dimensions: int
    query_prefix: str


class UnsupportedEmbeddingIdentity(Enum):
    PAYLOAD = "unsupported"


RecordedEmbeddingIdentity = EmbeddingIdentity | UnsupportedEmbeddingIdentity


def matches_catalog(
    recorded: RecordedEmbeddingIdentity | None, digest: str | None
):
    """Match the query encoder and input format to the sealed catalog."""
    expected = (
        embedding.MODEL,
        embedding.MODEL_DIGEST if digest is None else digest,
        embedding.DIMENSIONS,
        embedding.QUERY_PREFIX,
    )
    if recorded is None:
        # Unmarked catalogs can only use the original default profile.
        return expected == (
            embedding.ORIGINAL_MODEL,
            embedding.ORIGINAL_DIGEST,
            _V1_DIMENSIONS,
            _V1_QUERY_PREFIX,
        )
    return isinstance(recorded, EmbeddingIdentity) and expected == (
        recorded.model,
        recorded.model_digest,
        recorded.dimensions,
        recorded.query_prefix,
    )


def manifest_line(raw: bytes) -> bytes:
    if (
        not raw.endswith(b"\n")
        or raw.count(b"\n") != 1
        or b"\r" in raw
        or len(raw) - 1 > _MAX_MANIFEST_LINE_BYTES
    ):
        raise BundleError(
            "sealed manifest must be one newline-terminated JSON record"
        )
    return raw[:-1]


def verify_bundle_identity(manifest: Mapping[str, Any]) -> None:
    core = dict(manifest)
    del core["bundle_id"]
    try:
        calculated_bundle_id = hashlib.sha256(
            _canonical_json(core)
        ).hexdigest()
    except ProtocolError:
        raise BundleError(
            "catalog bundle identity cannot be reproduced"
        ) from None
    if calculated_bundle_id != manifest["bundle_id"]:
        raise BundleError("catalog bundle content identity is invalid")


def gzip_embedding_field(identity: EmbeddingIdentity) -> bytes:
    payload = _canonical_json(
        {"version": _EMBEDDING_VERSION, **identity._asdict()}
    )
    _embedding_identity(payload)
    return (
        struct.pack("<H2sH", len(payload) + 4, _EMBEDDING_EXTRA, len(payload))
        + payload
    )


def read_gzip_embedding_identity(
    descriptor: int,
) -> Optional[RecordedEmbeddingIdentity]:
    header = os.pread(descriptor, 16, 0)
    if (
        len(header) < 16
        or not header[3] & 4
        or header[12:14] != _EMBEDDING_EXTRA
    ):
        return None
    extra_size, _, size = struct.unpack_from("<H2sH", header, 10)
    if size != extra_size - 4 or size == 0:
        raise BundleError("catalog embedding identity extra field is invalid")
    return _embedding_identity(os.pread(descriptor, size, len(header)))


def _embedding_identity(payload: bytes) -> RecordedEmbeddingIdentity:
    try:
        value = _strict_json(payload)
    except ProtocolError:
        raise BundleError("catalog embedding identity is invalid") from None
    if not isinstance(value, dict):
        raise BundleError("catalog embedding identity is invalid")
    # The initial writer recorded the version 1 fields without a version.
    version = value.pop("version", 1)
    if not _exact_int(version, minimum=1):
        raise BundleError("catalog embedding identity is invalid")
    if version not in (1, _EMBEDDING_VERSION):
        return UnsupportedEmbeddingIdentity.PAYLOAD
    fields = set(EmbeddingIdentity._fields)
    if version == 1:
        fields -= {"dimensions", "query_prefix"}
    if not fields <= value.keys():
        raise BundleError("catalog embedding identity is invalid")
    extra = value.keys() - fields
    if version == 1:
        value.update(dimensions=_V1_DIMENSIONS, query_prefix=_V1_QUERY_PREFIX)
    identity = _known_embedding_identity(value)
    if extra:
        return UnsupportedEmbeddingIdentity.PAYLOAD
    if len(payload) > _MAX_EMBEDDING_BYTES:
        raise BundleError("catalog embedding identity is invalid")
    return identity


def _known_embedding_identity(value: dict[str, Any]) -> EmbeddingIdentity:
    model = value.get("model")
    digest = value.get("model_digest")
    inputs = value.get("input_sha256")
    if (
        not isinstance(model, str)
        or not isinstance(digest, str)
        or not isinstance(inputs, str)
        or not 0 < len(model) <= 200
        or not model.isprintable()
        or SHA256_RE.fullmatch(digest) is None
        or SHA256_RE.fullmatch(inputs) is None
    ):
        raise BundleError("catalog embedding identity is invalid")
    dimensions = value["dimensions"]
    prefix = value["query_prefix"]
    if (
        not _exact_int(dimensions, minimum=1)
        or not isinstance(prefix, str)
        or not prefix.isprintable()
    ):
        raise BundleError("catalog embedding identity is invalid")
    return EmbeddingIdentity(model, digest, inputs, dimensions, prefix)


def _strict_json(raw: bytes) -> Any:
    try:
        return strict_json(raw)
    except (UnicodeError, ValueError, RecursionError):
        raise ProtocolError("received malformed JSON") from None


def _canonical_json(value: Any) -> bytes:
    try:
        return compact_json(value)
    except (TypeError, ValueError, RecursionError):
        raise ProtocolError("cannot encode a bounded request") from None


def _exact_int(
    value: Any, *, minimum: int = 0, maximum: Optional[int] = None
) -> bool:
    return (
        type(value) is int
        and value >= minimum
        and (maximum is None or value <= maximum)
    )


def _exact_json_equal(left: Any, right: Any) -> bool:
    """Compare decoded JSON without Python's bool/int equivalence."""

    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return set(left) == set(right) and all(
            _exact_json_equal(left[key], right[key]) for key in left
        )
    if isinstance(left, list):
        return len(left) == len(right) and all(
            _exact_json_equal(a, b) for a, b in zip(left, right)
        )
    return bool(left == right)

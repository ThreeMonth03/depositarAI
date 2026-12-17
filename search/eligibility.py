"""Datasets withdrawn from search after their catalog was sealed.

A release serves an immutable catalog bundle and index, so a dataset that
became private or was removed upstream stays in them. This list removes such
datasets from every result instead. The product CLI writes it under the state
root; the conversation API mounts that directory read-only and reads the list
on every request, so a withdrawal applies without rebuilding anything.

The file must be in canonical form, so equal lists have equal SHA-256 and the
operator can compare the API's reported version with the state file.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
from types import MappingProxyType
from typing import Mapping

from search.serialization import strict_json

SCHEMA_VERSION = 1
DIRECTORY = "eligibility"
FILE_NAME = "withdrawn.json"
CHECKED_AT = "checked_at"
CONTAINER_ROOT = Path("/run/eligibility")
MAX_DATASETS = 10000
MAX_BYTES = 2 * 1024 * 1024
# not_found and private come from upstream checks; manual is an operator
# decision, such as a takedown request, that no upstream check reverses.
EVIDENCE = frozenset({"not_found", "private", "manual"})
DATASET_ID = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
)
OBSERVED_AT = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")


class EligibilityError(ValueError):
    """The withdrawal list is missing where required, or invalid."""


@dataclass(frozen=True)
class Withdrawals:
    version: int
    datasets: Mapping[str, Mapping[str, str]]
    sha256: str

    @property
    def ids(self) -> frozenset:
        return frozenset(self.datasets)

    def report(self) -> dict:
        return {
            "version": self.version,
            "sha256": self.sha256,
            "count": len(self.datasets),
        }


def encode(version: int, datasets: Mapping[str, Mapping[str, str]]) -> bytes:
    """Return the canonical bytes; :func:`parse` accepts only these."""
    value = {
        "schema_version": SCHEMA_VERSION,
        "version": version,
        "datasets": {
            key: {
                "evidence": entry["evidence"],
                "observed_at": entry["observed_at"],
            }
            for key, entry in datasets.items()
        },
    }
    text = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    )
    return text.encode("ascii") + b"\n"


def parse(raw: bytes) -> Withdrawals:
    """Validate one canonical withdrawal list.

    :raises EligibilityError: for any other shape, size or encoding.
    """
    if type(raw) is not bytes or len(raw) > MAX_BYTES:
        raise EligibilityError("eligibility_invalid")
    try:
        value = strict_json(raw)
    except ValueError:
        raise EligibilityError("eligibility_invalid") from None
    if (
        type(value) is not dict
        or set(value) != {"schema_version", "version", "datasets"}
        or type(value["schema_version"]) is not int
        or value["schema_version"] != SCHEMA_VERSION
        or type(value["version"]) is not int
        or type(value["datasets"]) is not dict
        or len(value["datasets"]) > MAX_DATASETS
        or not 0 <= value["version"] < 2**53
        # Version 0 is the list before any change; restorations can empty
        # a later version again.
        or value["version"] == 0
        and value["datasets"]
    ):
        raise EligibilityError("eligibility_invalid")
    for key, entry in value["datasets"].items():
        if (
            DATASET_ID.fullmatch(key) is None
            or type(entry) is not dict
            or set(entry) != {"evidence", "observed_at"}
            or entry["evidence"] not in EVIDENCE
            or type(entry["observed_at"]) is not str
            or OBSERVED_AT.fullmatch(entry["observed_at"]) is None
        ):
            raise EligibilityError("eligibility_invalid")
    if encode(value["version"], value["datasets"]) != raw:
        raise EligibilityError("eligibility_invalid")
    return Withdrawals(
        value["version"],
        MappingProxyType(
            {
                key: MappingProxyType(dict(entry))
                for key, entry in value["datasets"].items()
            }
        ),
        hashlib.sha256(raw).hexdigest(),
    )


EMPTY = parse(encode(0, {}))


class Reader:
    """Read the list on every call, reparsing only when its bytes change.

    The list is small, so comparing bytes is cheap and does not depend on
    file timestamps, which can repeat within their resolution. A missing file
    in an existing directory means nothing was ever withdrawn. A missing
    directory means the mount is absent, which must not silently serve
    withdrawn datasets.
    """

    def __init__(self, root: Path):
        self.root = Path(root)
        self._raw = None
        self._value = EMPTY

    def current(self) -> Withdrawals:
        try:
            with open(self.root / FILE_NAME, "rb") as handle:
                raw = handle.read(MAX_BYTES + 1)
        except FileNotFoundError:
            if not self.root.is_dir():
                raise EligibilityError("eligibility_unavailable") from None
            return EMPTY
        if raw != self._raw:
            self._value, self._raw = parse(raw), raw
        return self._value

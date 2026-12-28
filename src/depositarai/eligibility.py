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

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

from depositarai.ckan_ids import CKAN_UUID
from depositarai.serialization import strict_json

SCHEMA_VERSION = 1
FILE_NAME = "withdrawn.json"
CHECKED_AT = "checked_at"
# The mounted list excludes withdrawn datasets from every search.
CONTAINER_ROOT = Path("/run/eligibility")
MAX_DATASETS = 10000
MAX_BYTES = 2 * 1024 * 1024
# not_found and private come from upstream checks; manual is an operator
# decision, such as a takedown request, that no upstream check reverses.
EVIDENCE = frozenset({"not_found", "private", "manual"})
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
        raise EligibilityError(f"expected at most {MAX_BYTES} bytes")
    try:
        value = strict_json(raw)
    except ValueError:
        raise EligibilityError("expected valid JSON") from None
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
        raise EligibilityError(
            f"expected schema_version {SCHEMA_VERSION}, a whole version, and "
            f"at most {MAX_DATASETS} datasets, none in version 0"
        )
    for position, (key, entry) in enumerate(value["datasets"].items(), 1):
        if (
            CKAN_UUID.fullmatch(key) is None
            or type(entry) is not dict
            or set(entry) != {"evidence", "observed_at"}
            or type(entry["evidence"]) is not str
            or entry["evidence"] not in EVIDENCE
            or type(entry["observed_at"]) is not str
            or OBSERVED_AT.fullmatch(entry["observed_at"]) is None
        ):
            raise EligibilityError(
                f"entry {position} of datasets: expected a dataset ID with "
                f"evidence ({', '.join(sorted(EVIDENCE))}) and observed_at "
                "such as 2026-01-31T09:00:00Z"
            )
    if encode(value["version"], value["datasets"]) != raw:
        raise EligibilityError(
            "expected sorted keys, no spaces and one line break at the end"
        )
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
    file timestamps, which can repeat within their resolution. A configured
    mount must contain an explicit list, even before the first withdrawal.
    """

    def __init__(self, root: Path):
        self.root = Path(root)
        self._raw = None
        self._value = EMPTY

    def current(self) -> Withdrawals:
        try:
            with (self.root / FILE_NAME).open("rb") as handle:
                raw = handle.read(MAX_BYTES + 1)
        except FileNotFoundError:
            raise EligibilityError(
                f"eligibility_unavailable: {FILE_NAME} is missing"
            ) from None
        if raw != self._raw:
            self._value, self._raw = parse(raw), raw
        return self._value

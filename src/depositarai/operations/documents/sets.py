"""Freeze explicit private profile references for a single metadata
snapshot.
"""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Mapping, Sequence
from copy import deepcopy
from pathlib import Path
from typing import Any

from depositarai import private_io
from depositarai.catalog.policy import MAX_DOCUMENTS
from depositarai.catalog.resources import MAX_RESOURCES
from depositarai.ckan_ids import CKAN_UUID
from depositarai.operations.documents import controller
from depositarai.private_files import is_private_directory

MAX_SELECTED = MAX_DOCUMENTS * MAX_RESOURCES
MAX_SET_BYTES = 8 * 1024**2
ERROR_CODES = frozenset(
    {
        "document_profile_set_invalid",
        "document_profile_set_limit_exceeded",
        "document_profile_set_conflict",
    }
)
_FAILURE_CODE = re.compile(r"document_[a-z_]{1,80}\Z")


class ProfileSetError(ValueError):
    """A frozen set failed its private-file or explicit-reference contract."""


def validate(value: Mapping[str, Any]):
    """Validate and copy a sorted set, rejecting duplicate resource
    identities.
    """
    if (
        type(value) is not dict
        or set(value)
        != {
            "schema_version",
            "catalog_manifest_sha256",
            "source_sha256",
            "profiles",
            "failures",
        }
        or type(value["schema_version"]) is not int
        or value["schema_version"] != 1
        or any(
            type(value[key]) is not str
            or controller.SHA256.fullmatch(value[key]) is None
            for key in ("catalog_manifest_sha256", "source_sha256")
        )
        or type(value["profiles"]) is not list
        or type(value["failures"]) is not list
    ):
        raise ProfileSetError("document_profile_set_invalid")
    if (
        not 1
        <= len(value["profiles"]) + len(value["failures"])
        <= MAX_SELECTED
    ):
        raise ProfileSetError("document_profile_set_limit_exceeded")
    seen = set()
    for field, extra in (("profiles", "profile_sha256"), ("failures", "code")):
        previous = None
        for row in value[field]:
            if (
                type(row) is not dict
                or set(row) != {"dataset_id", "resource_id", extra}
                or any(
                    type(row[key]) is not str
                    or CKAN_UUID.fullmatch(row[key]) is None
                    for key in ("dataset_id", "resource_id")
                )
                or type(row[extra]) is not str
                or (
                    controller.SHA256
                    if extra == "profile_sha256"
                    else _FAILURE_CODE
                ).fullmatch(row[extra])
                is None
            ):
                raise ProfileSetError("document_profile_set_invalid")
            identity = (row["dataset_id"], row["resource_id"])
            if (previous is not None and identity <= previous) or row[
                "resource_id"
            ] in seen:
                raise ProfileSetError("document_profile_set_invalid")
            previous = identity
            seen.add(row["resource_id"])
    return deepcopy(value)


def publish(
    parent_fd: int,
    catalog_manifest_sha256: str,
    source_sha256: str,
    profiles: Sequence[Mapping[str, str]],
    failures: Sequence[Mapping[str, str]],
):
    """Publish a content-addressed set once; identical publication is
    idempotent.
    """
    try:
        if not is_private_directory(os.fstat(parent_fd)):
            raise ProfileSetError("document_profile_set_invalid")
        value = validate(
            {
                "schema_version": 1,
                "catalog_manifest_sha256": catalog_manifest_sha256,
                "source_sha256": source_sha256,
                "profiles": sorted(
                    profiles,
                    key=lambda row: (row["dataset_id"], row["resource_id"]),
                ),
                "failures": sorted(
                    failures,
                    key=lambda row: (row["dataset_id"], row["resource_id"]),
                ),
            }
        )
        raw = private_io.canonical(value)
        if len(raw) > MAX_SET_BYTES:
            raise ProfileSetError("document_profile_set_limit_exceeded")
        digest = hashlib.sha256(raw).hexdigest()
        name = "profile-set-" + digest + ".json"
        try:
            private_io.write_file(
                parent_fd, name, raw, max_bytes=MAX_SET_BYTES
            )
        except FileExistsError as error:
            if (
                private_io.read_file(
                    parent_fd, name, mode=0o600, max_bytes=MAX_SET_BYTES
                )
                != raw
            ):
                raise ProfileSetError(
                    "document_profile_set_conflict"
                ) from error
    except ProfileSetError:
        raise
    except (OSError, ValueError, TypeError, KeyError, RecursionError) as error:
        raise ProfileSetError("document_profile_set_invalid") from error
    else:
        return {"profile_set_file": name, "profile_set_sha256": digest}


def read(path: str | Path):
    """Read a canonical private set whose filename authenticates its exact
    bytes.
    """
    try:
        digest, value = controller.read_named_record(
            path, "profile-set-", MAX_SET_BYTES
        )
        return validate(value), digest
    except ProfileSetError:
        raise
    except (OSError, ValueError, TypeError, RecursionError) as error:
        raise ProfileSetError("document_profile_set_invalid") from error

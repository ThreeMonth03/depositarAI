"""Verify the sealed catalog bundle once per API process.

A release binds one immutable bundle path and manifest digest. Required readers
share a verified read-only copy. A different binding replaces the cached copy.
Optional facet preload can still verify independently without taking the lock.
"""

import re
import threading
import unicodedata
from collections.abc import Iterable, Mapping
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType
from typing import Any, NamedTuple

from depositarai import eligibility
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.errors import BundleError
from depositarai.catalog.formats import (
    EXTENSION_FORMATS,
    decode_upload,
    display_format,
)
from depositarai.catalog.layout import RESOURCE_CONTEXT_NAME
from depositarai.catalog.manifest import verified_rows
from depositarai.catalog.presentation import public_key
from depositarai.catalog.public_values import citation_text
from depositarai.catalog.resources import (
    MAX_RESOURCE_NAME_CHARS,
    resource_text,
)
from depositarai.catalog.search_terms import literal_text, specific_terms
from depositarai.ckan_ids import CKAN_UUID

from . import setup_errors
from .catalog_limits import MAX_MATCHED_RESOURCES, MAX_PUBLIC_KEYS
from .config import Settings
from .identifiers import public_key_index

_bundle_lock = threading.Lock()
_file_lock = threading.Lock()
_withdrawal_lock = threading.Lock()
_public_key_lock = threading.Lock()
_cached = {}
_readers = {}


def sealed_bundle(settings: Settings):
    return _bound_bundle(settings.bundle_path, settings.manifest_sha256)


def _bound_bundle(path: Path, manifest: str):
    key = (path, manifest)
    with _bundle_lock:
        bundle = _cached.get(key)
        if bundle is None:
            bundle = CatalogBundle.load(
                path,
                expected_manifest_sha256=manifest,
                verify_membership=False,
                retain_display=True,
            )
            _cached.clear()
            _cached[key] = bundle
        return bundle


def use_empty_catalog(settings: Settings):
    """Let a command that tries only the models search without a bundle."""
    empty = CatalogBundle("", settings.manifest_sha256, (), {}, {})
    with _bundle_lock:
        _cached.clear()
        _cached[settings.bundle_path, settings.manifest_sha256] = empty


@contextmanager
def readable():
    """Raise one error if the catalog or the withdrawals can't be read.

    An empty answer would say that a dataset isn't there.
    """
    try:
        yield
    except (BundleError, OSError) as error:
        raise eligibility.EligibilityError(
            "the catalog can't be read"
        ) from error


def read_facet_bundle(settings: Settings):
    """Read verified facet labels independently of the shared bundle lock."""
    # Startup has already verified the binding for public keys. A miss must
    # still allow an independent read without blocking required readers.
    key = (settings.bundle_path, settings.manifest_sha256)
    if (bundle := _cached.get(key)) is not None:
        return bundle
    return CatalogBundle.load(
        key[0],
        expected_manifest_sha256=key[1],
        verify_membership=False,
    )


def catalog_display_metadata(path: Path, manifest_sha256: str):
    """Read presentation evidence from the already validated bundle."""
    return _bound_bundle(path, manifest_sha256).display


def file_texts(path: Path, manifest_sha256: str):
    """Share the verified file texts even on concurrent first reads."""
    with _file_lock:
        return _file_texts(path, manifest_sha256)


@lru_cache(maxsize=1)
def _file_texts(path: Path, manifest_sha256: str):
    """Read what the refresh found in the files of each dataset.

    The first question about a file pays for it. It takes about 70 MiB.
    """
    rows = verified_rows(path, manifest_sha256, RESOURCE_CONTEXT_NAME)
    return MappingProxyType(
        {
            row["dataset_id"]: tuple(
                (item["context"], item["index_text"])
                for item in row["resources"]
            )
            for row in rows
            if row["resources"]
        }
    )


def filename_text(text: str):
    """Keep the spelling the visitor used, without enclosing quotes."""
    name = unicodedata.normalize("NFKC", text).strip()
    if name[:1] + name[-1:] in ('""', "''", "“”", "‘’", "「」", "『』"):
        name = name[1:-1].strip()
    return decode_upload(name) if "%" in name else name


def filename(text: str):
    """Return a complete basename with a known extension, or an empty key."""
    return _filename_key(filename_text(text))


def _filename_key(text: str):
    name = literal_text(text)
    stem, _, suffix = name.rpartition(".")
    if (
        stem
        and suffix in EXTENSION_FORMATS
        and "/" not in name
        and "\\" not in name
    ):
        return name
    return ""


def _stored_filename(file: Mapping[str, Any]):
    """Accept only a complete, distinctive stored basename."""
    if not file["upload_segment"] or "@" in file["format"]:
        return ""
    try:
        name = decode_upload(file["upload_segment"])
        resource_text(name, MAX_RESOURCE_NAME_CHARS)
    except ValueError:
        return ""
    if re.search(r"[%?#:]", name) or citation_text(name) != name:
        return ""
    key = _filename_key(name)
    stem = key.rpartition(".")[0].strip()
    if stem == "download" or CKAN_UUID.fullmatch(stem):
        return ""
    if not any(
        char.isalpha() for term in specific_terms(stem) for char in term
    ):
        return ""
    return key


class FileOwner(NamedTuple):
    dataset_id: str
    uploads: tuple[Mapping[str, Any], ...] = ()


def _owners_by_name(entries: Iterable[tuple[str, FileOwner]]):
    owners: dict[str, dict[str, FileOwner]] = {}
    for key, owner in entries:
        if key:
            group = owners.setdefault(key, {})
            if len(group) > MAX_PUBLIC_KEYS:
                continue
            current = group.setdefault(owner.dataset_id, owner)
            if (
                current is not owner
                and len(current.uploads) < MAX_MATCHED_RESOURCES
            ):
                group[owner.dataset_id] = FileOwner(
                    owner.dataset_id, current.uploads + owner.uploads
                )
    return owners


def _file_index(bundle: CatalogBundle):
    labels = _owners_by_name(
        (_filename_key(name), FileOwner(identifier))
        for identifier, row in bundle.condition_metadata.items()
        for name, _ in row["resource_names"]
    )
    stored = _owners_by_name(
        (
            _stored_filename(file),
            FileOwner(
                identifier,
                ({**file, "format": display_format(evidence) or ""},)
                if isinstance(file["id"], str)
                and CKAN_UUID.fullmatch(file["id"].lower())
                else (),
            ),
        )
        for identifier, row in bundle.display.items()
        for file, evidence in zip(
            row["resources"],
            bundle.condition_metadata[identifier]["resource_evidence"],
            strict=True,
        )
    )
    # Labels reserve their keys even when they have too many owners.
    return MappingProxyType(
        {
            key: tuple(group.values())
            for key, group in (stored | labels).items()
            if len(group) <= MAX_PUBLIC_KEYS
        }
    )


class CatalogLookups(NamedTuple):
    keys: Mapping[str, tuple[str, str] | None]
    files: Mapping[str, tuple[FileOwner, ...]]


@lru_cache(maxsize=1)
def _lookups(settings: Settings):
    bundle = sealed_bundle(settings)
    return CatalogLookups(
        public_key_index(bundle.documents, bundle.identifiers, bundle.display),
        _file_index(bundle),
    )


def lookups(settings: Settings):
    """Share both indexes for the same verified release binding."""
    with _public_key_lock:
        return _lookups(settings)


def public_keys(settings: Settings):
    """Index verified catalog identifiers once per release binding."""
    return lookups(settings).keys


def card_citation(
    settings: Settings, identifier: str, display: Mapping[str, Any]
):
    """Only cite a DOI that resolves uniquely in this catalog binding."""
    fields = dict(display.get("citation", {}))
    if (doi := fields.get("doi")) and public_keys(settings).get(
        public_key(doi)
    ) != (identifier, "doi"):
        del fields["doi"]
    return fields


def withdrawals(settings: Settings):
    """Return the current withdrawal list for this process's binding.

    Without a configured root (tests and development) nothing is withdrawn.
    :raises eligibility.EligibilityError: when a configured list is absent
        or invalid; callers fail closed.
    """
    root = settings.eligibility_root
    if root is None:
        return eligibility.EMPTY
    with _withdrawal_lock:
        reader = _readers.get(root)
        if reader is None:
            reader = _readers[root] = eligibility.Reader(root)
        try:
            with setup_errors.noted("withdrawal list"):
                return reader.current()
        except OSError:
            raise eligibility.EligibilityError(
                "eligibility_unavailable"
            ) from None


def clear():
    """Forget the verified copy; tests use this between fixture catalogs."""
    with _bundle_lock:
        _cached.clear()
    with _file_lock:
        _file_texts.cache_clear()
    with _public_key_lock:
        _lookups.cache_clear()
    with _withdrawal_lock:
        _readers.clear()

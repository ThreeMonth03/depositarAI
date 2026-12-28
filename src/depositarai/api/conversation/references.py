"""Resolve dataset keys and stored file names against the catalog."""

import asyncio
import re
from collections.abc import Sequence

from depositarai.api.shared.catalog import (
    filename,
    lookups,
    withdrawals,
)
from depositarai.api.shared.config import Settings
from depositarai.api.shared.identifiers import (
    reference_kind,
    verified_public_keys,
)
from depositarai.catalog.errors import BundleError
from depositarai.eligibility import EligibilityError


async def _reference_index(settings: Settings):
    """Read both indexes and the current withdrawals, or expose neither."""
    try:
        index = await asyncio.to_thread(lookups, settings)
        return index, withdrawals(settings).ids
    except (BundleError, EligibilityError, OSError):
        return None


async def _public_keys(settings: Settings, message: str):
    if found := await _reference_index(settings):
        index, withdrawn = found
        return verified_public_keys(index.keys, message, withdrawn)
    return None


async def reference(settings: Settings, message: str):
    """Return None for an unreadable catalog, () for a missing reference."""
    if name := filename(message):
        if not (found := await _reference_index(settings)):
            return None
        index, withdrawn = found
        return tuple(
            owner.dataset_id
            for owner in index.files.get(name, ())
            if owner.dataset_id not in withdrawn
        )
    if not (kind := reference_kind(message)):
        return ()
    keys = await _public_keys(settings, message)
    if keys is None:
        return None
    return tuple(dict.fromkeys(k.dataset_id for k in keys if k.kind == kind))


async def named(settings: Settings, message: str):
    """Return the datasets that a message names, without asking a model.

    The name of a dataset can also be a word or a number of any sentence, so
    only one with a mark such as "-" counts, or an ID.
    """
    keys = await _public_keys(settings, message)
    return list(
        dict.fromkeys(
            key.dataset_id
            for key in keys or ()
            if key.kind != "slug" or re.search("[-_/]", key.value)
        )
    )


async def looked_up(
    settings: Settings, message: str | None, shown: Sequence[str]
):
    """Repeat a complete filename or a public key that led the page."""
    if not message or not shown:
        return []
    if filename(message):
        return list(await reference(settings, message) or ())
    keys = await _public_keys(settings, message) or ()
    found = dict.fromkeys(key.dataset_id for key in keys)
    found = [key for key in found if key in shown]
    # The answer to a single ID leads the page. If it doesn't, the message
    # only mentions the ID.
    return found if len(found) > 1 or found == list(shown[:1]) else []

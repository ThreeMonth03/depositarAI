"""Resolve dataset keys and stored file names against the catalog."""

import asyncio
import re
from collections.abc import Sequence

from depositarai.api.shared.catalog import (
    filename,
    lookups,
    readable,
    withdrawals,
)
from depositarai.api.shared.config import Settings
from depositarai.api.shared.identifiers import (
    reference_kind,
    verified_public_keys,
)


async def _reference_index(settings: Settings):
    """Read both indexes and the current withdrawals.

    :raises EligibilityError: if one of them can't be read. The message then
        names something that nobody has looked up.
    """
    with readable():
        index = await asyncio.to_thread(lookups, settings)
        return index, withdrawals(settings).ids


async def _public_keys(settings: Settings, message: str):
    index, withdrawn = await _reference_index(settings)
    return verified_public_keys(index.keys, message, withdrawn)


async def _datasets_with_file(settings: Settings, name: str):
    index, withdrawn = await _reference_index(settings)
    return tuple(
        owner.dataset_id
        for owner in index.files.get(name, ())
        if owner.dataset_id not in withdrawn
    )


async def reference(settings: Settings, message: str):
    """Return the datasets of a file name, an ID or a DOI, or ()."""
    if name := filename(message):
        return await _datasets_with_file(settings, name)
    if not (kind := reference_kind(message)):
        return ()
    keys = await _public_keys(settings, message)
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
            for key in keys
            if key.kind != "slug" or re.search("[-_/]", key.value)
        )
    )


async def looked_up(
    settings: Settings, message: str | None, shown: Sequence[str]
):
    """Repeat a complete filename or a public key that led the page."""
    if not message or not shown:
        return []
    if name := filename(message):
        return list(await _datasets_with_file(settings, name))
    keys = await _public_keys(settings, message)
    found = dict.fromkeys(key.dataset_id for key in keys)
    found = [key for key in found if key in shown]
    # The answer to a single ID leads the page. If it doesn't, the message
    # only mentions the ID.
    return found if len(found) > 1 or found == list(shown[:1]) else []

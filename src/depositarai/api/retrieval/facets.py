"""Preload catalog labels and bound card counts and alternative choices."""

import asyncio
import json
from collections import Counter
from collections.abc import Collection, Iterable, Mapping, Sequence
from concurrent.futures import Future
from contextlib import suppress
from itertools import zip_longest
from threading import Thread
from typing import Any

from depositarai.api.shared import catalog
from depositarai.api.shared.config import Settings
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.choices import CHOICES, Choice, empty_choices
from depositarai.catalog.errors import BundleError
from depositarai.catalog.policy import MAX_FACET_OPTIONS

MAX_FACET_BYTES = 48 * 1024
FACET_PRELOAD_SECONDS = 5


def _facet_order(option: Mapping[str, Any]):
    value = option["value"]
    return -option["count"], value.casefold(), value


def _selected(condition: Mapping[str, Any]) -> set[str]:
    return set(condition.get("include", ())) | set(
        condition.get("exclude", ())
    )


def _facet_options(
    metadata: Sequence[Mapping[str, Any]],
    choice: Choice,
    condition: Mapping[str, Any],
):
    selected = _selected(condition)
    counts = Counter(
        value for row in metadata for value in set(choice.values(row))
    )
    return [
        {"value": value, "count": counts[value]}
        for value in counts.keys() | selected
    ]


def _facet_size(value: Mapping[str, Any]):
    return len(
        json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
    )


def _in_turn(available: Mapping[str, Sequence[dict[str, Any]]]):
    """Yield the best option of each field, then the second ones."""
    for batch in zip_longest(*available.values()):
        for name, option in zip(available, batch, strict=True):
            if option is not None:
                yield name, option


def bounded_facets(
    options: Mapping[str, Sequence[dict[str, Any]]],
    conditions: Mapping[str, Any] | None,
    budget: int = MAX_FACET_BYTES,
):
    """Reserve applied choices and bound the remaining options collectively."""
    conditions = conditions or {}
    facets, available = {}, {}
    for name, choices in options.items():
        condition = conditions.get(name) or {}
        selected = _selected(condition)
        facets[name] = [item for item in choices if item["value"] in selected]
        available[name] = sorted(
            (item for item in choices if item["value"] not in selected),
            key=_facet_order,
        )[: MAX_FACET_OPTIONS - len(facets[name])]
    remaining = budget - _facet_size(facets)
    for name, option in _in_turn(available):
        size = _facet_size(option) + 1
        if size <= remaining:
            facets[name].append(option)
            remaining -= size
    for items in facets.values():
        items.sort(key=_facet_order)
    return facets


def result_facets(
    metadata: Sequence[Mapping[str, Any]],
    conditions: Mapping[str, Any],
    empty: Collection[str] = frozenset(),
):
    """Count each label once per displayed dataset, but no empty choice."""
    return bounded_facets(
        {
            choice.name: _facet_options(
                metadata, choice, conditions.get(choice.name) or {}
            )
            for choice in CHOICES
            if choice.name not in empty
        },
        conditions,
    )


def _alternatives(
    facets: Mapping[str, Sequence[dict[str, Any]]],
    labels: Mapping[str, Mapping[str, Any]],
    rows: Mapping[str, str | None],
):
    """Keep the card order and fill the remaining slots with other values."""
    choices = {}
    for choice in CHOICES:
        name = choice.name
        if name not in facets:
            continue
        existing = {option["value"] for option in facets[name]}
        counts = Counter(
            value
            for key, field in rows.items()
            if field is None or field == name
            for value in set(choice.values(labels[key])) - existing
        )
        options = [
            {"value": value, "count": count} for value, count in counts.items()
        ]
        options.sort(key=_facet_order)
        choices[name] = options[: MAX_FACET_OPTIONS - len(existing)]
    remaining = MAX_FACET_BYTES - _facet_size(facets)
    extra: dict[str, list[str]] = {}
    for name, option in _in_turn(choices):
        value = option["value"]
        size = len(json.dumps(value, ensure_ascii=False).encode()) + 1
        if name not in extra:
            size += len(name) + 5
        if size <= remaining:
            extra.setdefault(name, []).append(value)
            remaining -= size
    return extra


class FacetLabels:
    """Share one optional catalog read across turns and readiness checks."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.bundle: CatalogBundle | None = None
        self.empty_choices: frozenset[str] = frozenset()
        self._preload: asyncio.Task[None] | None = None

    @property
    def metadata(self):
        return self.bundle.condition_metadata if self.bundle else None

    async def wait_for_preload(self):
        """Wait briefly for the optional facet labels during readiness."""
        with suppress(TimeoutError):
            await asyncio.wait_for(
                asyncio.shield(self.start_preload()),
                FACET_PRELOAD_SECONDS,
            )

    def start_preload(self):
        if self._preload is None:
            self._preload = asyncio.create_task(self._load_facets())
        return self._preload

    async def _load_facets(self):
        read: Future[CatalogBundle] = Future()
        # A blocked filesystem read can outlive the app. Keep it out of the
        # default executor so event-loop shutdown can also finish.
        try:
            Thread(target=self._read_facets, args=(read,), daemon=True).start()
            bundle = await asyncio.wrap_future(read)
            self.empty_choices = empty_choices(bundle.condition_metadata)
            self.bundle = bundle
        except Exception:  # noqa: BLE001
            # Optional labels stay absent for the rest of this process.
            pass

    def _read_facets(self, read: Future[CatalogBundle]):
        if not read.set_running_or_notify_cancel():
            return
        try:
            read.set_result(catalog.read_facet_bundle(self.settings))
        except Exception as error:  # noqa: BLE001
            # Relay every read failure to the awaiting request.
            read.set_exception(error)

    @property
    def supports_place(self):
        metadata = self.metadata
        return bool(metadata and "extent" in next(iter(metadata.values())))

    async def preferred_area_matches(
        self, key: str, identifiers: Iterable[str]
    ):
        from .index import code_area_members, place_state

        metadata = self.metadata
        if metadata is None:
            try:
                bundle = await asyncio.to_thread(
                    catalog.sealed_bundle, self.settings
                )
            except (BundleError, OSError):
                return None
            metadata = bundle.condition_metadata
        candidates = {
            key: metadata[key] for key in identifiers if key in metadata
        }
        members = code_area_members(candidates, key)
        return {
            identifier
            for identifier, row in candidates.items()
            if place_state(identifier, row, members, key) == "match"
        }

    def add_facets(
        self,
        result: dict[str, Any],
        candidates: Mapping[str, str | None] | None = None,
    ):
        """Count labels from the preloaded metadata for the final card IDs."""
        labels = self.metadata
        if labels is None:
            return
        applied = result["applied_conditions"] or {}
        rows = [labels.get(card["dataset_id"], {}) for card in result["cards"]]
        result["facets"] = result_facets(rows, applied, self.empty_choices)
        if candidates and (
            extra := _alternatives(result["facets"], labels, candidates)
        ):
            result["alternatives"] = extra

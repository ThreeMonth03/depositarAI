"""Check the order of normalization, enrichment and staging on failure."""

import contextlib
import errno
import json
import os
from collections.abc import (
    Mapping,
    MutableMapping,
    Sequence,
)
from typing import Any
from unittest import mock

from depositarai.catalog import metadata as catalog_metadata
from depositarai.catalog.build import (
    builder,
    policy,
    storage,
)
from tests.support.catalog_bundle import UUID_1, BundleFixture, _dataset
from tests.support.enrichment import RESOURCE_UUID


class CatalogBundleTests(BundleFixture):
    @contextlib.contextmanager
    def observe_build(self, events: list[str]):
        retained = []
        open_root, open_lock = storage._open_output_root, storage._open_lock
        clean_package = catalog_metadata.clean_package

        def normalize_record(
            row: Mapping[str, Any],
            counters: MutableMapping[str, Any],
            **options: Any,
        ):
            events.append("normalize")
            return clean_package(row, counters, **options)

        def root_descriptor(path: str):
            descriptor = open_root(path)
            retained.append(descriptor)
            return descriptor

        def lock_descriptor(descriptor: int):
            lock = open_lock(descriptor)
            retained.append(lock)
            return lock

        with (
            mock.patch.object(
                storage, "_open_output_root", side_effect=root_descriptor
            ),
            mock.patch.object(
                storage, "_open_lock", side_effect=lock_descriptor
            ),
            mock.patch.object(
                catalog_metadata,
                "clean_package",
                side_effect=normalize_record,
            ),
        ):
            yield
        self.assertEqual(len(retained), 2)
        for descriptor in retained:
            with self.assertRaises(OSError) as closed:
                os.fstat(descriptor)
            self.assertEqual(closed.exception.errno, errno.EBADF)

    def test_context_copy_precedes_ordered_normalization_and_duplicate_error(
        self,
    ):
        from collections.abc import Mapping

        rows = [_dataset(), _dataset(slug="duplicate-id")]
        source = self.write_jsonl(rows, "phase-order.jsonl")
        original_rows = json.dumps(rows, sort_keys=True)
        selected = {UUID_1: []}
        events = []

        class Selection(Mapping):
            def __iter__(self):
                events.append("context-keys")
                return iter(selected)

            def __len__(self):
                return len(selected)

            def __getitem__(self, name: str):
                events.append("context-value")
                return selected[name]

        def records():
            for row in rows:
                events.append("record")
                yield row
            events.append("records-exhausted")

        with (
            self.observe_build(events),
            mock.patch.object(
                builder.snapshot, "load_source", return_value=records()
            ),
            mock.patch.object(storage, "_make_staging_directory") as staged,
            self.assertRaisesRegex(
                policy.BundleError, "duplicate dataset UUID"
            ),
        ):
            builder.build_bundle(
                source, self.output, resource_context=Selection()
            )
        staged.assert_not_called()
        self.assertEqual(
            events,
            [
                "context-keys",
                "context-value",
                "record",
                "normalize",
                "record",
                "normalize",
            ],
        )
        self.assertEqual(selected, {UUID_1: []})
        self.assertEqual(json.dumps(rows, sort_keys=True), original_rows)

    def test_enrichment_fault_precedes_unknown_context_and_staging(self):
        source = self.write_jsonl([_dataset()], "enrichment-order.jsonl")
        selected = {UUID_1: [], RESOURCE_UUID: []}
        events = []
        failure = ValueError("synthetic enrichment failure")

        def enrich(
            corpus: dict[str, Any],
            context: Sequence[Mapping[str, Any]],
            counters: MutableMapping[str, Any],
            *,
            sealed: bool,
        ):
            events.append("enrich")
            self.assertIs(context, selected[UUID_1])
            self.assertFalse(sealed)
            raise failure

        with (
            self.observe_build(events),
            mock.patch.object(
                builder.normalize, "resource_enrichment", side_effect=enrich
            ),
            mock.patch.object(storage, "_make_staging_directory") as staged,
            self.assertRaises(ValueError) as raised,
        ):
            builder.build_bundle(
                source, self.output, resource_context=selected
            )
        self.assertIs(raised.exception, failure)
        self.assertEqual(events, ["normalize", "enrich"])
        self.assertEqual(selected, {UUID_1: [], RESOURCE_UUID: []})
        staged.assert_not_called()

"""Production metadata cache tests: real bundles, fake transport, no
services."""

import gzip
import time
from pathlib import Path
from unittest.mock import Mock

from depositarai.operations.metadata_sync import storage
from depositarai.operations.metadata_sync.options import SyncPolicy
from depositarai.operations.metadata_sync.profiles import ProfileSelection
from tests.metadata_sync.sync_fixture import SyncFixture, dataset
from tests.support.enrichment import resource_enrichment


class ProfilesTests(SyncFixture):
    def dataset_with_a_file(self):
        """Give the first dataset a file, and return its text as if read."""
        entry = resource_enrichment()
        file = entry["context"]
        resource = {
            "id": file["resource_id"],
            "name": file["name"],
            "format": file["format"],
            "url": file["url"],
        }
        self.rows[0].update(name="dataset-one", resources=[resource])
        return entry

    def read_night(self, baseline, read_files, **options):
        return self.sync(
            baseline=self.baseline(baseline),
            selection=ProfileSelection(
                carry_profiles=True, read_files=read_files
            ),
            **options,
        )

    def test_a_night_that_reads_files_still_warns_about_lost_notes(self):
        self.rows = [dataset(n) for n in range(1, 11)]
        entry = self.dataset_with_a_file()
        baseline = self.sync()
        for row in self.rows:
            row["notes"] = ""

        def read_files(_routed, _built, context, _deadline):
            context[self.rows[0]["id"]] = [entry]

        report = self.read_night(baseline, read_files)
        self.assertNotEqual(baseline["bundle_id"], report["bundle_id"])
        self.assertEqual(10, report["diff"]["lost_entries"]["notes"]["count"])

    def test_reading_files_leaves_the_time_for_the_second_build(self):
        baseline = self.sync()
        end = time.monotonic() + 1000
        read_files = Mock(return_value={})
        settings = SyncPolicy(outer_deadline=end)
        self.read_night(baseline, read_files, settings=settings)
        self.assertEqual(end - 95, read_files.call_args.args[-1])

    def test_a_cached_download_starts_without_the_file_texts(self):
        entry = self.dataset_with_a_file()
        plain = self.sync()

        def read_files(_routed, _built, context, _deadline):
            context[self.rows[0]["id"]] = [entry]

        night = self.read_night(plain, read_files)
        self.assertNotEqual(plain["bundle_id"], night["bundle_id"])
        calls = len(self.calls)
        again = self.sync(settings=SyncPolicy(ttl_seconds=3600))
        self.assertTrue(again["cache_hit"])
        self.assertEqual(calls, len(self.calls))
        self.assertEqual(plain["bundle_id"], again["bundle_id"])

    def test_records_that_change_while_files_are_read_are_refused(self):
        entry = self.dataset_with_a_file()
        baseline = self.sync()
        before = self.pointer().read_bytes()
        snapshot = Path(baseline["snapshot_path"])

        def read_files(_routed, _built, context, _deadline):
            context[self.rows[0]["id"]] = [entry]
            records = gzip.decompress(snapshot.read_bytes())
            snapshot.chmod(0o600)
            snapshot.write_bytes(
                gzip.compress(records.replace(b"Public", b"Secret"))
            )
            snapshot.chmod(0o400)

        with self.assertRaisesRegex(storage.SyncError, "source records"):
            self.read_night(baseline, read_files)
        self.assertEqual(before, self.pointer().read_bytes())

    def test_a_wrong_selection_is_refused_before_the_download(self):
        reader = Mock()
        for selection, word in (
            (ProfileSelection(read_files=reader), "read_files"),
            (ProfileSelection(carry_profiles=True), "baseline"),
        ):
            with (
                self.subTest(word),
                self.assertRaisesRegex(storage.SyncError, word),
            ):
                self.sync(selection=selection)
        reader.assert_not_called()
        self.assertEqual([], self.calls)
        self.assertEqual([], list(self.cache.iterdir()))

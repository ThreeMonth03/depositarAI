"""Verify acquisition reuse, invalidation and corrupt-cache failure
behavior."""

import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from depositarai.operations.documents import cache, source
from depositarai.private_io import canonical


class DocumentCacheTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(
            prefix="depositar-document-cache-"
        )
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "cache"
        self.item = {
            "id": "resource",
            "url": "https://data.depositar.io/data.csv",
            "format": "CSV",
            "size": 17,
            "last_modified": "2026-10-28",
        }
        self.body = b"station,pH\nA,7.2\n"
        self.headers = {
            "content_type": "text/csv",
            "etag": '"one"',
            "last_modified": "Wed, 28 Oct 2026 00:00:00 GMT",
        }

    def acquire(self, **options):
        with patch.object(
            source, "fetch", return_value=(self.body, self.headers)
        ) as fetch:
            result = source.acquire(self.root, self.item, **options)
        return result, fetch.call_count

    def record_path(self):
        key = cache.key_for(source.source_identity(self.item))
        return self.root / ("resource-" + key + ".json")

    def test_read_only_lock_neither_creates_nor_repairs_state(self):
        with self.assertRaisesRegex(cache.CacheError, "io_failed"):
            with cache.locked(self.root, read_only=True):
                self.fail("missing source cannot be created")
        self.assertFalse(self.root.exists())
        self.root.mkdir(mode=0o700)
        with self.assertRaisesRegex(cache.CacheError, "io_failed"):
            with cache.locked(self.root, read_only=True):
                self.fail("missing lock cannot be repaired")
        self.assertEqual(list(self.root.iterdir()), [])

    def test_bad_lock_options_do_not_create_a_folder(self):
        for options in ({"read_only": 0}, {"on_lock": "invalid"}):
            with (
                self.subTest(options=options),
                self.assertRaisesRegex(cache.CacheError, "lock_invalid"),
                cache.locked(self.root, **options),
            ):
                self.fail("entered the cache")
            self.assertFalse(self.root.exists())

    def test_the_folder_stays_bound_until_the_lock_is_released(self):
        with (
            self.assertRaisesRegex(cache.CacheError, "io_failed"),
            cache.locked(self.root) as fd,
        ):
            self.root.rename(self.root.with_name("old"))
            self.root.mkdir(mode=0o700)
        with self.assertRaises(OSError):
            os.fstat(fd)

    def test_receipt_read_failure_is_not_a_cache_miss(self):
        self.acquire(now=100)
        with (
            patch.object(cache.private_io, "read_file", side_effect=OSError),
            patch.object(source, "fetch") as fetch,
            self.assertRaisesRegex(source.SourceError, "body_invalid"),
        ):
            source.acquire(self.root, self.item, now=101)
        fetch.assert_not_called()

    def test_an_unreadable_object_is_not_treated_as_missing(self):
        identity = source.source_identity(self.item)
        with (
            cache.locked(self.root) as fd,
            patch.object(cache.private_io, "read_file", side_effect=OSError),
            patch.object(cache.private_io, "write_file") as write,
            self.assertRaisesRegex(cache.CacheError, "io_failed"),
        ):
            cache.store(
                fd,
                cache.key_for(identity),
                identity,
                self.body,
                self.headers,
                100,
            )
        write.assert_not_called()

    def test_a_folder_replaced_before_acquisition_is_never_used(self):
        opened = cache.private_io.open_directory
        entered = False

        def replace(*args, **kwargs):
            fd = opened(*args, **kwargs)
            self.root.rename(self.root.with_name("old"))
            self.root.mkdir(mode=0o700)
            return fd

        with (
            patch.object(
                cache.private_io, "open_directory", side_effect=replace
            ),
            self.assertRaisesRegex(cache.CacheError, "io_failed"),
            cache.locked(self.root),
        ):
            entered = True
        self.assertFalse(entered)

    def test_read_only_lock_is_shared_and_preserves_source_bytes(self):
        self.acquire(now=100)
        before = {p.name: p.read_bytes() for p in self.root.iterdir()}
        actual_open = os.open
        opens = []

        def opened(name, flags, *args, **kwargs):
            opens.append((name, flags))
            return actual_open(name, flags, *args, **kwargs)

        with patch.object(cache.os, "open", side_effect=opened):
            with cache.locked(self.root, read_only=True):
                with cache.locked(self.root, read_only=True):
                    pass
                with self.assertRaisesRegex(cache.CacheError, "busy"):
                    with cache.locked(self.root):
                        self.fail("shared readers exclude a writer")
        lock_flags = [flags for name, flags in opens if name == ".lock"]
        self.assertEqual(lock_flags[0] & os.O_ACCMODE, os.O_RDONLY)
        self.assertFalse(lock_flags[0] & os.O_CREAT)
        self.assertEqual(
            before, {p.name: p.read_bytes() for p in self.root.iterdir()}
        )

    def test_replaced_lock_is_reported_even_if_the_work_failed(self):
        entered = False
        with (
            self.assertRaisesRegex(cache.CacheError, "lock_invalid"),
            cache.locked(self.root),
        ):
            (self.root / ".lock").unlink()
            entered = True
            raise ValueError("the work failed")
        self.assertTrue(entered)

    def test_replaced_lock_is_reported_even_if_the_work_never_starts(self):
        def lose_the_lock(_verify):
            (self.root / ".lock").unlink()
            raise ValueError("refused")

        with (
            self.assertRaisesRegex(cache.CacheError, "lock_invalid"),
            cache.locked(self.root, on_lock=lose_the_lock),
        ):
            self.fail("the work started")

    def test_replaced_lock_is_detected_without_repair(self):
        self.acquire(now=100)
        with self.assertRaisesRegex(cache.CacheError, "lock_invalid"):
            with cache.locked(self.root, read_only=True):
                (self.root / ".lock").rename(self.root / "old-lock")
                replacement = self.root / ".lock"
                replacement.write_bytes(b"")
                replacement.chmod(0o600)
        self.assertTrue((self.root / "old-lock").exists())

    def test_body_budget_is_checked_before_body_io(self):
        self.acquire(now=100)
        identity = source.source_identity(self.item)
        with cache.locked(self.root, read_only=True) as descriptor:
            key = cache.key_for(identity)
            record = cache.load(
                descriptor, key, identity, max_body_bytes=len(self.body)
            )
            self.assertEqual(len(self.body), record["bytes"])
            with patch.object(
                cache.private_io, "read_file", wraps=cache.private_io.read_file
            ) as read:
                with self.assertRaisesRegex(cache.CacheError, "body_limit"):
                    cache.load(
                        descriptor,
                        key,
                        identity,
                        max_body_bytes=1,
                    )
                names = [call.args[1] for call in read.call_args_list]
                self.assertEqual(names, [self.record_path().name])

    def test_first_fetch_and_hit_preserve_body_and_original_acquisition_time(
        self,
    ):
        first, calls = self.acquire(now=100)
        self.assertEqual(1, calls)
        second, calls = self.acquire(now=101)
        self.assertEqual(0, calls)
        self.assertFalse(first["cache_hit"])
        self.assertTrue(second["cache_hit"])
        self.assertEqual(first["local_path"], second["local_path"])
        self.assertEqual(100, second["acquired_at"])
        self.assertEqual(
            hashlib.sha256(self.body).hexdigest(), second["sha256"]
        )
        self.assertEqual(self.body, second["local_path"].read_bytes())
        for key, value in self.headers.items():
            self.assertEqual(value, second[key])
        self.assertEqual(0o700, self.root.stat().st_mode & 0o777)
        for path in self.root.iterdir():
            self.assertEqual(0o600, path.stat().st_mode & 0o777)
        self.assertNotIn(self.item["url"], self.record_path().read_text())

    def test_full_size_body_can_be_reused_at_the_same_tick(self):
        self.acquire(now=0)
        result, calls = self.acquire(now=0)
        self.assertEqual(calls, 0)
        self.assertTrue(result["cache_hit"])
        identity = source.source_identity(self.item)
        key = cache.key_for(identity)
        with (
            patch.object(cache, "MAX_FILE_BYTES", len(self.body)),
            cache.locked(self.root) as fd,
        ):
            cache.store(fd, key, identity, self.body, self.headers, 0)
            record = cache.load(
                fd, key, identity, max_body_bytes=len(self.body)
            )
        self.assertEqual(record["bytes"], len(self.body))

    def test_expiry_and_explicit_refresh_fetch_again(self):
        self.acquire(now=100)
        _, calls = self.acquire(now=100 + source.CACHE_TTL_SECONDS - 1)
        self.assertEqual(0, calls)
        result, calls = self.acquire(now=100 + source.CACHE_TTL_SECONDS)
        self.assertEqual(1, calls)
        self.assertEqual(100 + source.CACHE_TTL_SECONDS, result["acquired_at"])
        _, calls = self.acquire(
            now=100 + source.CACHE_TTL_SECONDS + 1, refresh=True
        )
        self.assertEqual(1, calls)

    def test_resource_changes_invalidate_but_unrelated_metadata_reuses(self):
        self.acquire(now=100)
        for name, value in (
            ("description", "new description"),
            ("dataset_id", "other dataset"),
        ):
            with self.subTest(name=name):
                self.item[name] = value
                _, calls = self.acquire(now=101)
                self.assertEqual(0, calls)
        for name, value in (
            ("last_modified", "2026-10-29"),
            ("size", 18),
            ("format", "PDF"),
            ("url", "https://data.depositar.io/changed.csv"),
            ("id", "changed"),
        ):
            with self.subTest(name=name):
                self.item[name] = value
                _, calls = self.acquire(now=102)
                self.assertEqual(1, calls)

    def test_refresh_keeps_previous_content_objects(self):
        first, _ = self.acquire(now=100)
        self.body += b"B,7.3\n"
        second, _ = self.acquire(now=101, refresh=True)
        self.assertNotEqual(first["local_path"], second["local_path"])
        self.assertTrue(first["local_path"].is_file())
        self.assertTrue(second["local_path"].is_file())

    def test_source_failure_does_not_promote_stale_cache_or_replace_receipt(
        self,
    ):
        self.acquire(now=100)
        before = self.record_path().read_bytes()
        with patch.object(
            source,
            "fetch",
            side_effect=source.SourceError("document_source_http_failed"),
        ):
            with self.assertRaisesRegex(
                source.SourceError, "^document_source_http_failed$"
            ):
                source.acquire(
                    self.root, self.item, now=100 + source.CACHE_TTL_SECONDS
                )
        self.assertEqual(before, self.record_path().read_bytes())

    def test_receipt_identity_comparison_preserves_json_types(self):
        self.item["size"] = 1
        self.acquire(now=100)
        record = json.loads(self.record_path().read_text())
        record["source"]["declared_size"] = True
        self.record_path().write_bytes(canonical(record))
        with patch.object(source, "fetch") as fetch:
            with self.assertRaisesRegex(
                source.SourceError, "document_cache_record_invalid"
            ):
                source.acquire(self.root, self.item, now=101)
        fetch.assert_not_called()

    def test_corrupt_or_missing_body_never_causes_implicit_refetch(self):
        for corruption in ("changed", "missing", "mode", "symlink"):
            with self.subTest(corruption=corruption):
                self.root = self.root.parent / ("cache-" + corruption)
                result, _ = self.acquire(now=100)
                body = result["local_path"]
                if corruption == "changed":
                    body.write_bytes(self.body.replace(b"7.2", b"7.3"))
                elif corruption == "missing":
                    body.unlink()
                elif corruption == "mode":
                    body.chmod(0o644)
                else:
                    body.unlink()
                    body.symlink_to("/etc/hosts")
                with patch.object(source, "fetch") as fetch:
                    with self.assertRaisesRegex(
                        source.SourceError, "^document_cache_body_invalid$"
                    ):
                        source.acquire(
                            self.root, self.item, now=101, refresh=True
                        )
                    fetch.assert_not_called()

    def test_bad_receipt_fields_cannot_authorize_a_cache_hit(self):
        self.acquire(now=100)
        path = self.record_path()
        record = json.loads(path.read_bytes())
        for field, value in (
            ("schema_version", True),
            ("schema_version", 2),
            ("cache_key", "another"),
            ("acquired_at", True),
            ("acquired_at", -1),
            ("sha256", 1),
            ("content_type", None),
            ("etag", "a\nb"),
            ("etag", "a\x7fb"),
            ("etag", "a" * 513),
            ("bytes", len(self.body) + 1),
            ("bytes", float(len(self.body))),
        ):
            path.write_bytes(canonical({**record, field: value}))
            with (
                self.subTest(field=field, value=value),
                self.assertRaises(source.SourceError),
            ):
                self.acquire(now=101)
        path.write_bytes(json.dumps(record).encode())
        with self.assertRaisesRegex(source.SourceError, "record_invalid"):
            self.acquire(now=101)
        path.write_bytes(canonical({**record, "etag": "a" * 512}))
        self.assertTrue(self.acquire(now=101)[0]["cache_hit"])

    def test_an_invalid_object_name_stops_before_the_body_budget(self):
        self.acquire(now=100)
        path = self.record_path()
        record = json.loads(path.read_bytes())
        path.write_bytes(canonical({**record, "sha256": "bad"}))
        identity = source.source_identity(self.item)
        with (
            cache.locked(self.root) as fd,
            self.assertRaisesRegex(cache.CacheError, "record_invalid"),
        ):
            cache.load(fd, cache.key_for(identity), identity, max_body_bytes=1)

    def test_a_zero_length_receipt_is_invalid_before_reading_the_body(self):
        self.acquire(now=100)
        path = self.record_path()
        record = json.loads(path.read_bytes())
        path.write_bytes(canonical({**record, "bytes": 0}))
        with self.assertRaisesRegex(source.SourceError, "record_invalid"):
            self.acquire(now=101)

    def test_invalid_limits_are_rejected_even_on_a_miss(self):
        identity = source.source_identity(self.item)
        with cache.locked(self.root) as fd:
            for limit in (True, 0, cache.MAX_FILE_BYTES + 1):
                with self.assertRaisesRegex(cache.CacheError, "body_limit"):
                    cache.load(
                        fd,
                        cache.key_for(identity),
                        identity,
                        max_body_bytes=limit,
                    )
            for body in (b"", bytearray(self.body)):
                with self.assertRaisesRegex(cache.CacheError, "body_invalid"):
                    cache.store(
                        fd,
                        cache.key_for(identity),
                        identity,
                        body,
                        self.headers,
                        100,
                    )
        self.assertFalse(self.record_path().exists())

    def test_a_corrupt_shared_object_cannot_gain_a_second_receipt(self):
        first, _ = self.acquire(now=100)
        first["local_path"].write_bytes(b"corrupt")
        self.item["id"] = "other"
        with self.assertRaisesRegex(source.SourceError, "body_invalid"):
            self.acquire(now=101)
        self.assertFalse(self.record_path().exists())

    def test_missing_headers_do_not_publish_a_receipt(self):
        del self.headers["etag"]
        with self.assertRaisesRegex(source.SourceError, "io_failed"):
            self.acquire(now=100)
        self.assertFalse(self.record_path().exists())

    def test_receipt_validation_rejects_future_clock_and_invalid_shapes(self):
        for corruption in ("future", "extra", "duplicate", "digest", "bytes"):
            with self.subTest(corruption=corruption):
                self.root = self.root.parent / ("receipt-" + corruption)
                self.acquire(now=100)
                path = self.record_path()
                record = json.loads(path.read_text())
                if corruption == "future":
                    record["acquired_at"] = 102
                elif corruption == "extra":
                    record["private"] = "must not accept extra fields"
                elif corruption == "digest":
                    record["sha256"] = "../../outside"
                elif corruption == "bytes":
                    record["bytes"] = True
                if corruption == "duplicate":
                    path.write_bytes(
                        b'{"schema_version":1,"schema_version":1}\n'
                    )
                else:
                    path.write_bytes(canonical(record))
                with patch.object(source, "fetch") as fetch:
                    with self.assertRaises(source.SourceError):
                        source.acquire(self.root, self.item, now=101)
                    fetch.assert_not_called()

    def test_existing_unsafe_cache_and_lock_are_rejected(self):
        self.root.mkdir(mode=0o755)
        self.root.chmod(0o755)
        with self.assertRaisesRegex(
            source.SourceError, "^document_cache_io_failed$"
        ):
            source.acquire(self.root, self.item, now=100)
        self.root.chmod(0o700)
        (self.root / ".lock").symlink_to("/etc/hosts")
        with self.assertRaisesRegex(
            source.SourceError, "^document_cache_io_failed$"
        ):
            source.acquire(self.root, self.item, now=100)

    def test_root_lock_prevents_concurrent_acquisition(self):
        with cache.locked(self.root):
            with patch.object(source, "fetch") as fetch:
                with self.assertRaisesRegex(
                    source.SourceError, "^document_cache_busy$"
                ):
                    source.acquire(self.root, self.item, now=100)
                fetch.assert_not_called()

    def test_clock_and_options_require_exact_types(self):
        for options in (
            {"now": True},
            {"now": -1},
            {"now": 1.2},
            {"refresh": 1},
        ):
            with (
                self.subTest(options=options),
                self.assertRaises(source.SourceError),
            ):
                source.acquire(self.root, self.item, **options)

"""Check that derivation holds the original locks throughout the operation."""

import fcntl
import os
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from depositarai.operations.documents import (
    batches,
    cache,
    controller,
    derivation,
)
from tests.support.derivation import (
    DerivationFixture,
)


class DerivationTests(DerivationFixture):
    @contextmanager
    def replacement_lock(self, root, name, events):
        path = root / name
        original_inode = path.stat().st_ino
        path.rename(root / (name + "-original"))
        descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertNotEqual(original_inode, os.fstat(descriptor).st_ino)
            events.append("replacement exclusively held")
            yield
        finally:
            os.close(descriptor)

    def assert_lock_replacement_refused(self, plane):
        owner, name = (
            (cache, "locked") if plane == "cache" else (batches, "_state")
        )
        selected = self.origin if plane == "origin" else self.target
        selected = (
            self.origin / "acquisition" if plane == "cache" else selected
        )
        lock = ".lock" if plane == "cache" else ".profiles.lock"
        original = getattr(owner, name)
        events = []
        lock_names = {
            ".profiles.lock",
            ".lock",
            ".profiles.lock-original",
            ".lock-original",
        }
        before = {
            p: data
            for p, data in self.snapshot(self.origin).items()
            if p.name not in lock_names
        }

        @contextmanager
        def swapped(root, **options):
            with original(root, **options) as value:
                if Path(root) == selected:
                    with self.replacement_lock(Path(root), lock, events):
                        yield value
                else:
                    yield value

        with patch.object(owner, name, side_effect=swapped):
            with self.assertRaises(derivation.DerivationError):
                self.derive()
        self.assertEqual(events, ["replacement exclusively held"])
        self.assertEqual(list((self.target / "profiles").iterdir()), [])
        self.assertEqual(list((self.target / "outcomes").iterdir()), [])
        self.assertEqual(
            batches.status(self.target, self.bplan)["pending_count"], 3
        )
        self.assertEqual(
            before,
            {
                p: data
                for p, data in self.snapshot(self.origin).items()
                if p.name not in lock_names
            },
        )

    def test_replacement_cache_lock_never_becomes_held_proof(self):
        self.assert_lock_replacement_refused("cache")

    def test_a_cache_lock_replaced_after_reading_blocks_publication(self):
        read = cache.load
        events = []

        def replace(*args, **kwargs):
            record = read(*args, **kwargs)
            lock = self.origin / "acquisition"
            self.enterContext(self.replacement_lock(lock, ".lock", events))
            return record

        with (
            patch.object(cache, "load", replace),
            self.assertRaises(derivation.DerivationError),
        ):
            self.derive()
        self.assertEqual(["replacement exclusively held"], events)
        self.assertEqual([], list((self.target / "profiles").iterdir()))
        self.assertEqual([], list((self.target / "outcomes").iterdir()))

    def test_replacement_origin_lock_never_becomes_held_proof(self):
        self.assert_lock_replacement_refused("origin")

    def test_replacement_target_lock_never_becomes_held_proof(self):
        self.assert_lock_replacement_refused("target")

    def test_absent_state_proof_never_falls_back_to_named_identity(self):
        original = batches._state

        @contextmanager
        def without_guard(root, **options):
            options.pop("on_lock", None)
            with original(root, **options) as value:
                yield value

        with patch.object(batches, "_state", side_effect=without_guard):
            with self.assertRaises(derivation.DerivationError):
                self.derive()
        self.assertEqual(list((self.target / "profiles").iterdir()), [])

    def test_absent_cache_proof_never_falls_back_to_named_identity(self):
        original = cache.locked

        @contextmanager
        def without_guard(root, **options):
            options.pop("on_lock", None)
            with original(root, **options) as value:
                yield value

        with patch.object(cache, "locked", side_effect=without_guard):
            with self.assertRaises(derivation.DerivationError):
                self.derive()
        self.assertEqual(list((self.target / "profiles").iterdir()), [])

    def test_source_cache_missing_lock_is_never_created(self):
        lock = self.origin / "acquisition/.lock"
        lock.unlink()
        before = self.snapshot(self.origin)
        with self.assertRaisesRegex(
            derivation.DerivationError, "cache_invalid"
        ):
            self.derive()
        self.assertFalse(lock.exists())
        self.assertEqual(before, self.snapshot(self.origin))
        self.assertEqual(list((self.target / "profiles").iterdir()), [])

    def test_source_exclusive_state_lock_blocks_derivation(self):
        with controller._state(self.origin, create=False):
            with self.assertRaises(derivation.DerivationError):
                self.derive()
        self.assertEqual(list((self.target / "profiles").iterdir()), [])

    def test_source_exclusive_cache_lock_blocks_derivation(self):
        with cache.locked(self.origin / "acquisition"):
            with self.assertRaises(derivation.DerivationError):
                self.derive()
        self.assertEqual(list((self.target / "profiles").iterdir()), [])

    def test_target_exclusive_lock_blocks_derivation(self):
        with controller._state(self.target, create=False):
            with self.assertRaises(derivation.DerivationError):
                self.derive()
        self.assertEqual(list((self.target / "profiles").iterdir()), [])

    def test_replaced_source_state_lock_refuses_before_publication(self):
        actual = derivation._lineage

        def replaced(*args):
            (self.origin / ".profiles.lock").rename(
                self.origin / "original-lock"
            )
            path = self.origin / ".profiles.lock"
            path.write_bytes(b"")
            path.chmod(0o600)
            return actual(*args)

        with patch.object(derivation, "_lineage", side_effect=replaced):
            with self.assertRaises(derivation.DerivationError):
                self.derive()
        self.assertEqual(list((self.target / "profiles").iterdir()), [])
        self.assertEqual(list((self.target / "outcomes").iterdir()), [])

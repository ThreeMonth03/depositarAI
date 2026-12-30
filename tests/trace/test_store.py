"""Private ownership, immutable events, limits and expiry using temp roots."""

import os
import shutil
import stat
import tempfile
import unittest
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from depositarai.private_io import canonical
from depositarai.trace.contract import (
    CAPTURE_STATUSES,
    validate_event,
)
from depositarai.trace.limits import TraceLimits
from depositarai.trace.replay import render
from depositarai.trace.store import TraceStore
from depositarai.trace.worker import TraceSink

from .fixtures import IDENTIFIER, OTHER, event, overview_update


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.base / "traces"
        self.now = [1000.0]
        self.store = TraceStore(self.root, clock=lambda: self.now[0])

    def test_two_immutable_turns_modes_and_sealing(self):
        first = event()
        self.assertEqual(self.store.append(first), "captured")
        first["input"]["query"] = "changed later"
        self.assertEqual(self.store.append(event(2)), "captured")
        self.assertFalse(self.store.export(IDENTIFIER)["complete"])
        marker = self.root / IDENTIFIER / ".unsealed.json"
        marker.unlink()
        self.assertFalse(self.store.export(IDENTIFIER)["complete"])
        self.assertTrue(self.store.seal(IDENTIFIER))
        exported = self.store.export(IDENTIFIER)
        self.assertTrue(exported["complete"])
        self.assertEqual(
            exported["events"][0]["input"]["query"], "climate 2024 CSV"
        )
        self.assertEqual(self.store.append(event()), "incomplete")
        self.assertEqual(self.store.append(event(2)), "incomplete")
        self.assertEqual(self.store.export(IDENTIFIER), exported)
        self.assertEqual(stat.S_IMODE(self.root.stat().st_mode), 0o700)
        directory = self.root / IDENTIFIER
        self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)
        for path in directory.iterdir():
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_old_record_is_readable_and_deletable_after_restart(self):
        self.assertEqual(self.store.append(event()), "captured")
        folder = self.root / IDENTIFIER
        manifest = (folder / "manifest.json").read_bytes()
        self.assertIn(b'"test_session_id"', manifest)
        self.assertNotIn(b'"shared_search_id"', manifest)
        for name in (".unsealed.json", "turn-001.json"):
            raw = (folder / name).read_bytes()
            self.assertIn(b'"shared_search_id"', raw)
            self.assertNotIn(b'"test_session_id"', raw)
            old = raw.replace(b'"shared_search_id"', b'"test_session_id"')
            (folder / name).write_bytes(
                old.replace(b'"consent_version"', b'"notice_version"')
            )
        self.assertIn(b'"consent_version"', raw)
        self.assertNotIn(b'"notice_version"', raw)
        restarted = TraceStore(self.root, clock=lambda: self.now[0])
        exported = restarted.export(IDENTIFIER)
        self.assertEqual(exported["manifest"]["shared_search_id"], IDENTIFIER)
        self.assertEqual(exported["events"], [event()])
        self.assertIn("| 1 |", render(exported))
        self.assertTrue(restarted.delete(IDENTIFIER))
        self.assertFalse(folder.exists())

    def test_inspection_skips_one_newer_record_as_a_whole(self):
        self.store.append(event())
        self.store.append(event(2))
        self.store.append(event(identifier=OTHER))
        newer = self.root / IDENTIFIER / "turn-002.json"
        data = dict(event(2), trace_version=8, a=1, b=2, c=3, d=4)
        newer.write_bytes(canonical(data))
        with self.assertLogs(
            "depositarai.trace.store", level="WARNING"
        ) as log:
            rows = self.store.inspect()
        self.assertEqual([row["shared_search_id"] for row in rows], [OTHER])
        self.assertEqual(len(log.records), 1)
        self.assertNotIn(IDENTIFIER, log.output[0])
        self.assertEqual(newer.read_bytes(), canonical(data))
        with self.assertRaises(ValueError):
            self.store.export(IDENTIFIER)

    def test_conflicting_record_fields_are_refused(self):
        turn = event()
        with self.assertRaises(ValueError):
            validate_event({**turn, "test_session_id": IDENTIFIER})
        turn["consent"]["notice_version"] = turn["consent"]["consent_version"]
        with self.assertRaises(ValueError):
            validate_event(turn)

    def test_nothing_prolongs_a_record(self):
        turn = event()
        self.store.append(turn)
        end = self.store.export(IDENTIFIER)["manifest"]["expires_at"]
        self.now[0] = end - 1
        self.store.attach_overview(overview_update(turn))
        self.store.gap(IDENTIFIER, 3, "revoked")
        self.assertEqual("captured", self.store.append(event(2)))
        self.assertTrue(self.store.seal(IDENTIFIER))
        self.store.prune()
        self.assertEqual(
            [end], [row["expires_at"] for row in self.store.inspect()]
        )
        self.now[0] = end
        self.store.prune()
        self.assertEqual([], self.store.inspect())

    def test_withdrawal_before_publication_leaves_no_new_turn(self):
        self.store.append(event())
        before = self.store.export(IDENTIFIER)
        self.assertEqual(
            "revoked", self.store.append(event(2), allowed=lambda: False)
        )
        self.assertEqual(before, self.store.export(IDENTIFIER))

    def test_overview_retains_turn_and_expiry_when_fenced_or_oversize(self):
        turn = event()
        update = overview_update(turn)
        cap = len(canonical(validate_event(turn)))
        store = TraceStore(
            self.root,
            replace(TraceLimits(), max_event_bytes=cap),
            clock=lambda: self.now[0],
        )
        self.assertEqual("captured", store.append(turn))
        before = store.export(IDENTIFIER)
        self.assertEqual(
            "incomplete", store.attach_overview({**update, "epoch": 1})
        )
        self.assertEqual("oversize", store.attach_overview(update))
        self.assertEqual(before, store.export(IDENTIFIER))

    def test_overview_budget_includes_the_new_unsealed_marker(self):
        turn = event()
        update = overview_update(turn)
        self.store.append(turn)
        self.store.seal(IDENTIFIER)
        folder = self.root / IDENTIFIER
        amended = turn | {"overview": update["overview_update"]}
        size = (folder / "manifest.json").stat().st_size + len(
            canonical(amended)
        )
        self.store.limits = replace(TraceLimits(), max_session_bytes=size)
        self.assertEqual("session_limit", self.store.attach_overview(update))
        self.assertTrue(self.store.export(IDENTIFIER)["complete"])

    def test_overview_fits_when_only_the_replaced_turn_grows(self):
        turn = event()
        update = overview_update(turn)
        self.store.append(turn)
        folder = self.root / IDENTIFIER
        amended = turn | {"overview": update["overview_update"]}
        size = len(canonical(amended)) + sum(
            p.stat().st_size
            for p in folder.iterdir()
            if p.name != "turn-001.json"
        )
        self.store.limits = replace(
            TraceLimits(), max_session_bytes=size, max_total_bytes=size
        )
        self.assertEqual("captured", self.store.attach_overview(update))
        self.assertEqual(size, sum(p.stat().st_size for p in folder.iterdir()))

    def test_overview_amendment_checks_fence_and_round_trips_once(self):
        turn = event()
        update = overview_update(turn)
        self.store.append(turn)
        self.assertEqual(
            "revoked",
            self.store.attach_overview(update, allowed=lambda: False),
        )
        self.assertEqual("captured", self.store.attach_overview(update))
        self.assertEqual("incomplete", self.store.attach_overview(update))
        self.assertTrue(self.store.seal(IDENTIFIER))
        stored = self.store.export(IDENTIFIER)["events"][0]
        self.assertEqual(
            turn | {"overview": update["overview_update"]}, stored
        )

    def test_an_unrelated_overview_cannot_damage_a_sealed_search(self):
        turn = event()
        self.store.append(turn)
        self.assertTrue(self.store.seal(IDENTIFIER))
        before = self.store.export(IDENTIFIER)
        update = overview_update(turn)
        update["overview_update"]["dataset_ids"] = [
            "12345678-1234-1234-1234-123456789abc"
        ]
        self.assertEqual(
            "projection_invalid", self.store.attach_overview(update)
        )
        self.assertEqual(before, self.store.export(IDENTIFIER))

    def test_late_overview_keeps_the_search_incomplete_until_resealed(self):
        turn = event()
        update = overview_update(turn)
        self.assertEqual("captured", self.store.append(turn))
        self.assertTrue(self.store.seal(IDENTIFIER))
        cuts = []

        def record(operation):
            def step(*args, **kwargs):
                result = operation(*args, **kwargs)
                root = self.base / str(len(cuts))
                shutil.copytree(self.root, root)
                cuts.append((operation.__name__, root))
                return result

            return step

        with ExitStack() as stack:
            for name in ("fsync", "link", "unlink", "replace"):
                stack.enter_context(
                    patch.object(os, name, record(getattr(os, name)))
                )
            self.assertEqual("captured", self.store.attach_overview(update))
            self.assertTrue(self.store.seal(IDENTIFIER))

        # The marker appears before the turn changes and leaves only after
        # the sealed manifest has reached disk.
        marker = ["fsync", "link", "unlink", "fsync"]
        replace_file = ["fsync", "replace", "fsync"]
        self.assertEqual(
            marker + replace_file * 2 + ["unlink", "fsync"],
            [name for name, _ in cuts],
        )
        amended = turn | {"overview": update["overview_update"]}
        for number, (name, root) in enumerate(cuts):
            with self.subTest(number=number, operation=name):
                store = TraceStore(root, clock=lambda: self.now[0])
                saved = store.export(IDENTIFIER)
                self.assertEqual(
                    [turn if number < 5 else amended], saved["events"]
                )
                self.assertEqual(
                    number == 0 or number >= 10, saved["complete"]
                )

    def test_only_the_original_successful_request_accepts_an_overview(self):
        turn = event()
        update = overview_update(turn)
        self.store.append(turn)
        wrong = {**update, "request_id": OTHER}
        self.assertEqual("incomplete", self.store.attach_overview(wrong))
        failed = event(identifier=OTHER)
        failed["output"].update(
            status="unavailable", state=failed["state_before"]
        )
        failed["state_after"] = failed["state_before"]
        self.store.append(failed)
        self.assertEqual(
            "incomplete", self.store.attach_overview(overview_update(failed))
        )

    def test_delete_blocks_later_turns_and_gaps_across_writers(self):
        self.store.append(event())
        self.store.append(event(identifier=OTHER))
        operator = TraceStore(self.root)
        self.assertTrue(operator.delete(IDENTIFIER))
        for writer in (self.store, TraceStore(self.root)):
            self.assertEqual("revoked", writer.append(event(2)))
            writer.gap(IDENTIFIER, 3, "queue_full")
            self.assertFalse((self.root / IDENTIFIER).exists())
        self.assertEqual(
            "captured", self.store.append(event(2, identifier=OTHER))
        )

    def test_new_writer_cannot_seal_or_extend_open_old_generation(self):
        self.store.append(event())
        restarted = TraceStore(self.root, clock=lambda: self.now[0])
        self.assertEqual(restarted.append(event(2)), "incomplete")
        self.assertFalse(restarted.seal(IDENTIFIER))
        self.assertFalse(restarted.export(IDENTIFIER)["complete"])

    def test_a_suffix_without_the_first_turn_cannot_be_sealed(self):
        self.store.append(event())
        self.store.append(event(2))
        self.store.seal(IDENTIFIER)
        directory = self.root / IDENTIFIER
        manifest = self.store.export(IDENTIFIER)["manifest"]
        second = directory / "turn-002.json"
        saved = second.rename(self.base / "turn")
        self.assertFalse(self.store.export(IDENTIFIER)["complete"])
        saved.rename(second)
        manifest["turns"] = [2]
        (directory / "manifest.json").write_bytes(canonical(manifest))
        (directory / "turn-001.json").unlink()
        self.assertFalse(self.store.seal(IDENTIFIER))
        self.assertFalse(self.store.export(IDENTIFIER)["complete"])

    def test_incomplete_evidence_cannot_be_sealed_or_exported_as_complete(
        self,
    ):
        turn = event()
        turn["capture"].update(complete=False, gaps=["cancelled"])
        self.store.append(turn)
        self.assertFalse(self.store.seal(IDENTIFIER))
        folder = self.root / IDENTIFIER
        (folder / ".unsealed.json").unlink()
        path = folder / "manifest.json"
        manifest = self.store.export(IDENTIFIER)["manifest"]
        path.write_bytes(canonical(dict(manifest, sealed=True)))
        self.assertFalse(self.store.export(IDENTIFIER)["complete"])

    def test_empty_sealed_record_is_incomplete(self):
        self.store.gap(IDENTIFIER, 1, "queue_full")
        folder = self.root / IDENTIFIER
        (folder / ".unsealed.json").unlink()
        manifest = self.store.export(IDENTIFIER)["manifest"]
        manifest.update(sealed=True, gaps=[])
        (folder / "manifest.json").write_bytes(canonical(manifest))
        self.assertFalse(self.store.export(IDENTIFIER)["complete"])

    def test_expiry_refuses_export_and_prune_only_expired_session(self):
        self.store.append(event())
        self.now[0] += self.store.limits.ttl_seconds - 1
        self.store.append(event(identifier=OTHER))
        self.now[0] += 1
        for read in (self.store.export, self.store.inspect):
            with self.assertRaisesRegex(ValueError, "trace_expired"):
                read(IDENTIFIER)
        # Until it is deleted, it must not hide the others.
        with self.assertLogs("depositarai.trace.store") as log:
            [row] = self.store.inspect()
        self.assertEqual(OTHER, row["shared_search_id"])
        self.assertEqual(
            ["trace_inspect_expired count=1"],
            [record.getMessage() for record in log.records],
        )
        self.assertEqual(self.store.prune(), 1)
        self.assertFalse((self.root / IDENTIFIER).exists())
        self.assertTrue((self.root / OTHER).is_dir())

    def test_prune_recovers_a_staged_manifest_and_unreadable_turn(self):
        self.store.append(event())
        directory = self.root / IDENTIFIER
        alias = directory / (".record-" + "a" * 32)
        manifest = directory / "manifest.json"
        os.link(manifest, alias)
        turn = directory / "turn-001.json"
        turn.write_text("{")

        self.assertEqual(0, self.store.prune())
        self.assertFalse(alias.exists())
        self.assertTrue(turn.exists())
        os.link(manifest, alias)
        self.now[0] += self.store.limits.ttl_seconds
        self.assertEqual(1, self.store.prune())
        self.assertFalse(directory.exists())

    def test_delete_removes_unpublished_staging(self):
        self.store.append(event())
        for identifier in (IDENTIFIER, OTHER):
            with self.subTest(identifier=identifier):
                directory = self.root / identifier
                directory.mkdir(mode=0o700, exist_ok=True)
                staged = directory / (".record-" + "b" * 32)
                staged.touch(mode=0o600)
                self.assertTrue(self.store.delete(identifier))
                self.assertFalse(directory.exists())
                self.assertFalse(self.store.delete(identifier))

    def test_a_cut_staged_turn_cannot_join_the_next_turn(self):
        self.store.append(event())
        folder = self.root / IDENTIFIER
        staged = folder / (".record-" + "c" * 32)
        staged.write_bytes(canonical(event(2))[:40])
        staged.chmod(0o600)

        self.assertEqual([event()], self.store.export(IDENTIFIER)["events"])
        self.assertFalse(staged.exists())
        self.assertEqual("captured", self.store.append(event(3)))
        self.assertEqual(
            [event(), event(3)], self.store.export(IDENTIFIER)["events"]
        )

    def test_recovery_keeps_the_published_turn(self):
        value = event()
        self.store.append(value)
        directory = self.root / IDENTIFIER
        alias = directory / (".record-" + "c" * 32)
        os.link(directory / "turn-001.json", alias)
        self.assertEqual([value], self.store.export(IDENTIFIER)["events"])
        self.assertFalse(alias.exists())
        self.assertEqual("captured", self.store.append(event(2)))

    def test_staging_link_to_an_external_file_is_left_alone(self):
        self.store.append(event())
        directory = self.root / IDENTIFIER
        external = self.base / "external"
        external.touch(mode=0o600)
        external.write_text("preserve")
        alias = directory / (".record-" + "d" * 32)
        os.link(external, alias)
        with self.assertRaisesRegex(ValueError, "trace_file_unsafe"):
            self.store.delete(IDENTIFIER)
        self.assertTrue(alias.exists())
        self.assertTrue((directory / "manifest.json").exists())
        self.assertEqual("preserve", external.read_text())

    def test_two_staged_files_are_not_a_single_interrupted_publication(self):
        self.store.append(event())
        directory = self.root / IDENTIFIER
        for suffix in ("a", "b"):
            (directory / (".record-" + suffix * 32)).touch(mode=0o600)
        before = set(directory.iterdir())
        with self.assertRaisesRegex(ValueError, "trace_directory_limit"):
            self.store.delete(IDENTIFIER)
        self.assertEqual(set(directory.iterdir()), before)

    def test_prune_continues_past_a_foreign_file_above_the_cap(self):
        self.assertEqual(self.store.limits.max_sessions, 100)
        for number in range(100):
            identifier = f"{number:032x}"
            self.assertEqual(
                self.store.append(event(identifier=identifier)), "captured"
            )
        self.assertEqual(
            self.store.append(event(identifier=OTHER)), "session_limit"
        )
        foreign = self.root / OTHER / "notes.txt"
        foreign.parent.mkdir(mode=0o700)
        foreign.write_text("preserve")
        self.now[0] += self.store.limits.ttl_seconds
        with self.assertLogs(
            "depositarai.trace.store", level="WARNING"
        ) as warnings:
            self.assertEqual(self.store.prune(), 100)
        self.assertEqual(
            warnings.output,
            ["WARNING:depositarai.trace.store:trace_prune_skipped count=1"],
        )
        self.assertEqual(
            {path.name for path in self.root.iterdir()}, {OTHER, ".trace.lock"}
        )
        self.assertEqual(foreign.read_text(), "preserve")

    def test_deletion_works_after_the_session_limit_is_lowered(self):
        self.store.append(event())
        self.store.append(event(identifier=OTHER))
        smaller = TraceStore(self.root, replace(TraceLimits(), max_sessions=1))
        self.assertEqual(
            "session_limit", smaller.append(event(identifier="3" * 32))
        )
        self.assertTrue(smaller.delete(IDENTIFIER))
        self.assertFalse(smaller.delete(IDENTIFIER))
        self.assertTrue((self.root / OTHER / "turn-001.json").is_file())

    def test_old_records_count_and_expire_after_lowering_limits(self):
        first = event()
        first["output"]["message"] = "a" * 1000
        new = event(identifier=OTHER)
        size = len(canonical(validate_event(new)))
        for limits in (
            replace(TraceLimits(), max_turns=1),
            replace(TraceLimits(), max_event_bytes=size),
        ):
            with self.subTest(limits=limits):
                self.now[0] = 1000.0
                self.store.append(first)
                self.store.append(event(2))
                folder = self.root / IDENTIFIER
                used = sum(path.stat().st_size for path in folder.iterdir())
                smaller = TraceStore(
                    self.root,
                    replace(limits, max_total_bytes=used),
                    clock=lambda: self.now[0],
                )
                self.assertEqual("total_limit", smaller.append(new))
                expiry = self.now[0] + self.store.limits.ttl_seconds
                self.now[0] = expiry - 1
                self.assertEqual(0, smaller.prune())
                self.now[0] = expiry
                self.assertEqual(1, smaller.prune())
                self.store.append(first)
                self.store.append(event(2))
                self.assertTrue(smaller.delete(IDENTIFIER))

    def test_old_record_allows_a_new_session_under_a_lower_turn_limit(self):
        self.store.append(event())
        self.store.append(event(2))
        smaller = TraceStore(
            self.root,
            replace(TraceLimits(), max_turns=1),
            clock=lambda: self.now[0],
        )
        self.assertEqual("captured", smaller.append(event(identifier=OTHER)))
        self.assertEqual(
            "session_limit", smaller.append(event(2, identifier=OTHER))
        )
        self.assertTrue(smaller.delete(IDENTIFIER))

    def test_a_record_with_an_unreadable_manifest_expires_and_is_deleted(self):
        folder = self.root / IDENTIFIER

        def damage(content):
            self.store.append(event())
            (folder / "manifest.json").write_text(content)

        for content in ("", "{", '{"trace_version": 2}'):
            with self.subTest(content=content):
                damage(content)
                expiry = folder.stat().st_mtime
                expiry += self.store.limits.ttl_seconds
                self.now[0] = expiry - 1
                self.assertEqual(0, self.store.prune())
                self.now[0] = expiry
                self.assertEqual(1, self.store.prune())
                damage(content)
                self.assertTrue(self.store.delete(IDENTIFIER))
                self.assertEqual([".trace.lock"], os.listdir(self.root))

    def test_oversize_turn_and_session_caps(self):
        size = len(canonical(validate_event(event())))
        limits = replace(TraceLimits(), max_event_bytes=size - 1)
        store = TraceStore(self.root, limits)
        self.assertEqual(store.append(event()), "oversize")
        self.assertFalse(self.root.exists())
        limits = replace(TraceLimits(), max_turns=1)
        store = TraceStore(self.root, limits)
        self.assertEqual(store.append(event()), "captured")
        self.assertEqual(store.append(event(2)), "session_limit")
        tiny = TraceStore(
            self.base / "tiny", replace(limits, max_session_bytes=1)
        )
        self.assertEqual(tiny.append(event()), "session_limit")
        self.assertEqual(
            list((self.base / "tiny").iterdir())[0].name, ".trace.lock"
        )

    def test_global_bytes_and_session_count_caps(self):
        store = TraceStore(self.root, replace(TraceLimits(), max_sessions=1))
        self.assertEqual(store.append(event()), "captured")
        self.assertEqual(
            store.append(event(identifier=OTHER)), "session_limit"
        )
        used = sum(
            path.stat().st_size for path in (self.root / IDENTIFIER).iterdir()
        )
        bounded = TraceStore(
            self.base / "bounded",
            replace(TraceLimits(), max_total_bytes=used + 100),
        )
        self.assertEqual(bounded.append(event()), "captured")
        self.assertEqual(
            bounded.append(event(identifier=OTHER)), "total_limit"
        )
        self.assertEqual(bounded.append(event(2)), "total_limit")
        self.assertEqual(len(bounded.export(IDENTIFIER)["events"]), 1)

    def test_a_damaged_record_counts_but_does_not_stop_new_ones(self):
        def size(identifier):
            folder = self.root / identifier
            return sum(path.stat().st_size for path in folder.iterdir())

        self.store.append(event(identifier=OTHER))
        needed = size(OTHER)
        self.store.delete(OTHER)
        self.store.append(event())
        (self.root / IDENTIFIER / "manifest.json").write_text("{")
        needed += size(IDENTIFIER)
        for limits, status in (
            ({"max_sessions": 1}, "session_limit"),
            ({"max_total_bytes": needed - 1}, "total_limit"),
            ({"max_total_bytes": needed}, "captured"),
        ):
            with self.subTest(limits=limits):
                store = TraceStore(
                    self.root,
                    replace(TraceLimits(), **limits),
                    clock=lambda: self.now[0],
                )
                self.assertEqual(status, store.append(event(identifier=OTHER)))
                store.delete(OTHER)

    def test_gap_persists_without_payload_and_prevents_sealing(self):
        self.store.append(event())
        self.store.gap(IDENTIFIER, 2, "projection_invalid")
        self.assertFalse(self.store.seal(IDENTIFIER))
        value = self.store.export(IDENTIFIER)
        self.assertEqual(
            value["manifest"]["gaps"],
            [{"turn": 2, "status": "projection_invalid"}],
        )
        self.assertEqual(len(value["events"]), 1)
        directory = self.root / IDENTIFIER
        (directory / ".unsealed.json").unlink()
        value["manifest"]["sealed"] = True
        (directory / "manifest.json").write_bytes(canonical(value["manifest"]))
        self.assertFalse(self.store.export(IDENTIFIER)["complete"])

    def test_export_rejects_misplaced_records(self):
        self.store.append(event())
        directory = self.root / IDENTIFIER
        for name in (".unsealed.json", "manifest.json", "turn-001.json"):
            if name == "manifest.json":
                self.store.seal(IDENTIFIER)
            path = directory / name
            raw = path.read_bytes()
            path.write_bytes(raw.replace(IDENTIFIER.encode(), OTHER.encode()))
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.store.export(IDENTIFIER)
            path.write_bytes(raw)
        path.rename(directory / "turn-002.json")
        with self.assertRaises(ValueError):
            self.store.export(IDENTIFIER)

    def test_interrupted_deletion_preserves_the_expiry(self):
        self.store.append(event())
        folder = self.root / IDENTIFIER
        unlink = os.unlink

        def interrupt(name, **options):
            if name == "turn-001.json":
                raise OSError()
            unlink(name, **options)

        with (
            patch("os.unlink", side_effect=interrupt),
            self.assertRaises(OSError),
        ):
            self.store.delete(IDENTIFIER)
        self.assertTrue((folder / "manifest.json").exists())

    def test_repeated_turn_in_manifest_is_not_a_valid_export(self):
        self.store.append(event())
        manifest = self.store.export(IDENTIFIER)["manifest"]
        manifest["turns"] = [1, 1]
        path = self.root / IDENTIFIER / "manifest.json"
        path.write_bytes(canonical(manifest))
        with self.assertRaisesRegex(
            ValueError, "trace_manifest_turns_invalid"
        ):
            self.store.export(IDENTIFIER)

    def test_reopening_a_sealed_record_counts_only_the_bytes_added(self):
        for operation in ("turn", "gap"):
            with self.subTest(operation=operation):
                store = TraceStore(self.base / operation, clock=lambda: 1000.0)
                folder = store.root / IDENTIFIER

                def write():
                    if operation == "gap":
                        store.gap(IDENTIFIER, 2, "shutdown")
                        return None
                    return store.append(event(2))

                store.append(event())
                self.assertTrue(store.seal(IDENTIFIER))
                write()
                size = sum(p.stat().st_size for p in folder.iterdir())
                self.assertTrue(store.delete(IDENTIFIER))
                store.append(event())
                self.assertTrue(store.seal(IDENTIFIER))
                before = {p.name: p.read_bytes() for p in folder.iterdir()}

                for limits, limit in (
                    (TraceLimits(max_session_bytes=size - 1), "session_limit"),
                    (TraceLimits(max_total_bytes=size - 1), "total_limit"),
                ):
                    store.limits = limits
                    if operation == "turn":
                        self.assertEqual(write(), limit)
                    else:
                        with self.assertRaisesRegex(
                            ValueError, "trace_gap_capacity"
                        ):
                            write()
                    after = {p.name: p.read_bytes() for p in folder.iterdir()}
                    self.assertEqual(before, after)

                store.limits = replace(
                    TraceLimits(), max_session_bytes=size, max_total_bytes=size
                )
                write()
                self.assertEqual(
                    size, sum(p.stat().st_size for p in folder.iterdir())
                )

    def test_gap_admission_preserves_manifest_bytes(self):
        self.store.generation = "a" * 32
        sink = TraceSink(self.root)
        self.addCleanup(sink.close)
        gaps = {
            1: "oversize",
            100: "shutdown",
            2: "queue_full",
            3: "session_limit",
            4: "total_limit",
            5: "unavailable",
            6: "incomplete",
            7: "projection_invalid",
        }
        for turn, status in gaps.items():
            self.assertEqual(
                sink.note_gap(IDENTIFIER, 0, turn, status), status
            )
            self.store.gap(IDENTIFIER, turn, status)

        for status in CAPTURE_STATUSES - set(gaps.values()):
            self.assertEqual(
                sink.note_gap(IDENTIFIER, 0, 1, status), "unavailable"
            )
            if status != "revoked":
                with self.assertRaisesRegex(
                    ValueError, "^trace_manifest_gap_invalid$"
                ):
                    self.store.gap(IDENTIFIER, 1, status)
        self.store.gap(IDENTIFIER, 1, "revoked")

        for turn in (True, 0, 1.0):
            self.assertEqual(
                sink.note_gap(IDENTIFIER, 0, turn, "shutdown"), "unavailable"
            )
            with self.assertRaisesRegex(
                ValueError, "^trace_manifest_gap_invalid$"
            ):
                self.store.gap(IDENTIFIER, turn, "shutdown")
        with self.assertRaises(TypeError):
            sink.note_gap(IDENTIFIER, 0, 1, [])
        with self.assertRaises(TypeError):
            self.store.gap(IDENTIFIER, 1, [])
        self.assertEqual(
            sink.note_gap(IDENTIFIER, 0, 101, "shutdown"), "unavailable"
        )
        self.store.gap(IDENTIFIER, 101, "incomplete")
        gaps[100] = "incomplete"

        expected = {
            "trace_version": 1,
            "test_session_id": IDENTIFIER,
            "created_at": 1000.0,
            "expires_at": 605800.0,
            "turns": [],
            "gaps": [
                {"turn": turn, "status": gaps[turn]} for turn in sorted(gaps)
            ],
            "sealed": False,
            "writer_id": "a" * 32,
        }
        manifest = self.root / IDENTIFIER / "manifest.json"
        self.assertEqual(manifest.read_bytes(), canonical(expected))

    def test_delete_idempotent_refuses_unknown_or_symlink_files(self):
        self.store.append(event())
        sentinel = self.root / IDENTIFIER / "foreign.txt"
        sentinel.write_text("preserve")
        with self.assertRaises(ValueError):
            self.store.delete(IDENTIFIER)
        self.assertEqual(sentinel.read_text(), "preserve")
        sentinel.unlink()
        target = self.base / "secret"
        target.write_text("preserve")
        path = self.root / IDENTIFIER / "turn-001.json"
        saved = path.read_bytes()
        path.unlink()
        path.symlink_to(target)
        with self.assertRaises((ValueError, OSError)):
            self.store.delete(IDENTIFIER)
        self.assertEqual(target.read_text(), "preserve")
        path.unlink()
        path.write_bytes(saved)
        path.chmod(0o600)
        self.assertTrue(self.store.delete(IDENTIFIER))
        self.assertFalse(self.store.delete(IDENTIFIER))

    def test_bad_ids_and_unsafe_roots_are_rejected(self):
        for identifier in ("../elsewhere", "", "a" * 31, "A" * 32):
            with self.assertRaises(ValueError):
                self.store.delete(identifier)
        self.root.mkdir(mode=0o755)
        with self.assertRaises(ValueError):
            self.store.append(event())
        self.root.rmdir()
        self.root.symlink_to(self.base)
        with self.assertRaises(ValueError):
            self.store.append(event())

    def test_inode_replacement_prevents_any_delete(self):
        from depositarai.trace import files

        self.store.append(event())
        original = files.remove_session

        def replaced(root, identifier, owned, directory):
            path = self.root / identifier / "turn-001.json"
            path.unlink()
            path.write_text("foreign replacement")
            path.chmod(0o600)
            return original(root, identifier, owned, directory)

        with patch.object(files, "remove_session", replaced):
            with self.assertRaisesRegex(ValueError, "trace_file_changed"):
                self.store.delete(IDENTIFIER)
        self.assertTrue((self.root / IDENTIFIER / "manifest.json").exists())
        self.assertEqual(
            (self.root / IDENTIFIER / "turn-001.json").read_text(),
            "foreign replacement",
        )

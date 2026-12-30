"""The file with the catalog that visitors can download."""

import gzip
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import (
    closing,
    redirect_stderr,
)
from dataclasses import replace
from datetime import timedelta
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from depositarai import eligibility, private_io
from depositarai.operations.deployment.refresh import export as refresh_export
from depositarai.operations.deployment.refresh import record
from depositarai.operations.deployment.refresh import status as refresh_status
from depositarai.operations.deployment.refresh import visibility as watchdog
from depositarai.operations.metadata_sync import ckan, storage
from depositarai.serialization import canonical_json
from tests.support.catalog_export import saved_contents

from .stand_in_site import (
    EXTENT_A,
    RefreshFixture,
)


class ExportTests(RefreshFixture):
    def test_failed_manual_rollback_keeps_a_current_download(self):
        self.set_window()
        self.assertEqual(0, self.run_cli()[0])
        archive = refresh_export.offered(self.root)
        saved = archive.read_bytes()
        for hour in (10, 22):
            self.wall = self.wall.replace(hour=hour)
            with patch.object(
                self.cluster, "verify_route", side_effect=TimeoutError
            ):
                self.assertEqual(1, self.run_cli("--rollback")[0])
            self.assertEqual(saved, archive.read_bytes())

    def test_success_writes_the_routed_catalog_for_download(self):
        self.set_window()
        with patch.object(
            subprocess, "check_output", wraps=subprocess.check_output
        ) as run:
            code, result = self.run_cli()
        self.assertEqual((0, "refreshed"), (code, result["status"]))
        count = self.state()["active"]["documents"]
        self.assertEqual(count, len(self.downloaded()))
        commands = [
            call.args[0][4]
            for call in run.call_args_list
            if str(call.args[0][3]).endswith("/previous/catalog.py")
        ]
        self.assertEqual(["search", "show"], commands)

    def test_incompatible_files_are_never_offered(self):
        self.set_window()
        original = refresh_export.export.export

        def incompatible(*args, **kwargs):
            count = original(*args, **kwargs)
            with closing(sqlite3.connect(args[1])) as db, db:
                db.execute("ALTER TABLE files DROP COLUMN canonical_format")
            return count

        with (
            patch.object(refresh_export.export, "export", incompatible),
            redirect_stderr(StringIO()) as stderr,
        ):
            _, result = self.run_cli()
        self.assertEqual("refreshed", result["status"])
        self.assertFalse(refresh_export.offered(self.root).exists())
        self.assertIn("k3s_refresh_catalog_file_failed", stderr.getvalue())

    def first_download(self):
        """Run the first night, and return the file that it offers."""
        self.set_window()
        self.run_cli()
        return refresh_export.offered(self.root)

    def test_quiet_night_rebuilds_a_damaged_archive(self):
        path = self.first_download()
        expected = self.downloaded()
        data = path.read_bytes()
        path.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
        self.set_window(day=16)
        self.assertEqual("unchanged", self.run_cli()[1]["status"])
        self.assertEqual(expected, self.downloaded())
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        self.assertEqual(
            digest, path.with_name("made-from").read_text().split()[-1]
        )

    def test_quiet_night_keeps_the_download_until_the_revision_changes(self):
        path = self.first_download()
        before = path.read_bytes()
        stamp = path.stat().st_mtime_ns
        self.set_window(day=16)
        self.assertEqual("unchanged", self.run_cli()[1]["status"])
        self.assertEqual(stamp, path.stat().st_mtime_ns)
        self.assertEqual(before, path.read_bytes())

        routed = watchdog.routed_inputs

        def upgraded(*args, **kwargs):
            inputs = routed(*args, **kwargs)
            return replace(
                inputs, active={**inputs.active, "revision": "2" * 40}
            )

        with patch.object(watchdog, "routed_inputs", upgraded):
            refresh_export.replace_outdated(self.root / "config.json")
        self.assertNotEqual(before, path.read_bytes())

    def test_a_corrected_name_keeps_the_cache_and_manual_withdrawal(self):
        site = replace(ckan.SITE, filter="organization:parks")
        old = site.settings()
        marker = self.root / "cache/cache.json"
        original = {**storage.MARKER, "site": old}
        marker.write_bytes(canonical_json(original))
        self.use_patch(storage, "MARKER", original)
        self.use_patch(ckan, "SITE", site)
        self.cfg["environment"] = {"DEPOSITAR_SITE": json.dumps(old)}
        withdrawn = self.rows[0]["id"]
        self.withdrawn[withdrawn] = {
            "evidence": "manual",
            "observed_at": "2026-07-01T00:00:00Z",
        }
        self.set_window()
        self.assertEqual("refreshed", self.run_cli()[1]["status"])
        before = self.downloaded()
        self.assertNotIn(withdrawn, before)

        name = {**site.name, "en": "Public Data"}
        corrected = {**old, "name": name}
        self.cfg["environment"]["DEPOSITAR_SITE"] = json.dumps(corrected)
        self.use_patch(storage, "MARKER", {**original, "site": corrected})
        self.use_patch(refresh_export.export, "SITE", replace(site, name=name))
        self.set_window(day=16)
        self.assertEqual("unchanged", self.run_cli()[1]["status"])
        self.assertEqual(storage.MARKER, json.loads(marker.read_bytes()))
        self.assertEqual(before, self.downloaded())
        with (
            closing(sqlite3.connect(":memory:")) as file,
            gzip.open(refresh_export.offered(self.root)) as packed,
        ):
            file.deserialize(packed.read())
            self.assertEqual(
                (name["en"],),
                file.execute(
                    "SELECT value FROM site WHERE key='name'"
                ).fetchone(),
            )

    def test_a_dataset_withdrawn_by_hand_stays_out_of_the_file(self):
        withdrawn = self.rows[0]["id"]
        self.set_window()
        self.run_cli()
        before = self.downloaded()
        self.assertIn(withdrawn, before)

        self.withdrawn[withdrawn] = {
            "evidence": "manual",
            "observed_at": "2026-07-01T00:00:00Z",
        }
        self.set_window(day=16)
        _, result = self.run_cli()
        self.assertEqual("unchanged", result["status"])
        self.assertEqual(before - {withdrawn}, self.downloaded())
        # A source can spell a UUID in upper case.
        mixed = "abcdef12-0000-4000-8000-000000000001"
        self.withdrawn[mixed] = self.withdrawn[withdrawn]
        self.set_window(day=17)
        with patch.object(
            refresh_export.export,
            "read_records",
            return_value=[{"id": mixed.upper()}],
        ):
            self.run_cli()
        self.assertEqual(set(), self.downloaded())

    def test_download_refuses_unverified_catalog_or_partial_mount(self):
        self.set_window()
        self.run_cli()
        module = refresh_export
        file = module.offered(self.root)
        config = self.root / "config.json"
        spec = self.standbys[record.api_name(self.routed)]["spec"]
        mount = spec["template"]["spec"]["containers"][0]["volumeMounts"][0]
        for change in (
            {"readOnly": False},
            {"subPathExpr": "old"},
            {"mountPath": "/wrong"},
            {},
        ):
            self.assertTrue(file.exists())
            if not change:
                self.manifests[self.routed] = "a" * 64
            original = mount.copy()
            mount.update(change)
            with redirect_stderr(StringIO()):
                module.replace_outdated(config)
            self.assertFalse(file.exists())
            mount.clear()
            mount.update(original)
            if change:
                module.replace_outdated(config)

    def test_the_hourly_check_replaces_only_an_outdated_file(self):
        module = refresh_export
        self.set_window()
        self.run_cli()
        config, file = self.root / "config.json", module.offered(self.root)

        def replaced():
            before = file.stat().st_ino, file.stat().st_mtime_ns
            module.replace_outdated(config)
            return before != (file.stat().st_ino, file.stat().st_mtime_ns)

        self.assertFalse(replaced())
        # An older release changed the list and knew nothing of the file.
        withdrawn = self.rows[0]["id"]
        self.withdrawn[withdrawn] = {
            "evidence": "manual",
            "observed_at": "2026-07-01T00:00:00Z",
        }
        self.assertTrue(replaced())
        self.assertNotIn(withdrawn, self.downloaded())
        self.assertFalse(replaced())
        # A refresh switched the catalog and stopped before it wrote the file.
        self.extent(EXTENT_A)
        self.assertEqual("refreshed", self.run_window(day=16)["status"])
        self.assertTrue(replaced())
        self.assertFalse(replaced())
        # It stopped between the switch and the record of it.
        state = self.state()
        state["pending"] = state["active"]
        (self.root / record.STATE).write_text(json.dumps(state))
        with redirect_stderr(StringIO()) as stderr:
            module.replace_outdated(config)
        self.assertFalse(file.exists())
        self.assertIn("k3s_refresh_catalog_file_failed", stderr.getvalue())

    def test_busy_export_leaves_the_download_and_alarm_alone(self):
        path = self.first_download()
        before = path.read_bytes()
        with (
            private_io.locked_directory(self.root),
            patch.object(refresh_status, "record_download") as alarm,
            redirect_stderr(StringIO()) as stderr,
        ):
            refresh_export.replace_outdated(self.root / "config.json")
        self.assertEqual(before, path.read_bytes())
        alarm.assert_not_called()
        self.assertEqual("", stderr.getvalue())

    def test_export_failure_removes_the_file_before_releasing_the_lock(self):
        path = self.first_download()
        original = Path.unlink

        def remove(file, **kwargs):
            if file == path:
                with self.assertRaises(BlockingIOError):
                    with private_io.locked_directory(self.root):
                        pass
            original(file, **kwargs)

        with (
            patch.object(Path, "unlink", remove),
            patch.object(watchdog, "routed_inputs", side_effect=OSError),
            redirect_stderr(StringIO()),
        ):
            refresh_export.replace_outdated(self.root / "config.json")
        self.assertFalse(path.exists())

    def test_an_outdated_download_is_gone_before_export_begins(self):
        self.set_window()
        self.run_cli()
        module = refresh_export
        file = module.offered(self.root)
        file.with_name("made-from").unlink()
        original = module.export.export

        def export(*args, **kwargs):
            self.assertFalse(file.exists())
            return original(*args, **kwargs)

        with patch.object(module.export, "export", side_effect=export):
            with private_io.locked_directory(self.root) as fd:
                module._write(self.cfg, fd, keep_current=True)
        self.assertTrue(file.exists())

    def test_the_download_includes_the_text_of_public_files(self):
        self.set_window()
        module = refresh_export
        record = self.rows[0]
        record["resources"] = [{"id": "file"}]
        self.run_cli()
        with (
            patch.object(module.export, "read_records", return_value=[record]),
            patch.object(
                module.export,
                "read_contents",
                return_value=[
                    ("PDF", None, None, "Water", record["id"], "file")
                ],
            ),
        ):
            with private_io.locked_directory(self.root) as fd:
                module._write(self.cfg, fd, keep_current=False)
        with (
            gzip.open(module.offered(self.root)) as stream,
            closing(sqlite3.connect(":memory:")) as db,
        ):
            db.deserialize(stream.read())
            self.assertEqual(
                [("Water",)],
                db.execute("SELECT text FROM file_contents").fetchall(),
            )

    def test_same_filename_keeps_only_the_public_datasets_columns(self):
        self.set_window()
        removed, kept = self.rows[:2]
        for row, key in ((removed, "old"), (kept, "new")):
            row["resources"] = [
                {"id": key, "name": "data.csv", "format": "CSV"}
            ]
        self.run_cli()
        self.withdrawn[removed["id"]] = {
            "evidence": "manual",
            "observed_at": "2026-07-01T00:00:00Z",
        }
        contents = saved_contents(
            self.root,
            (removed["id"], "old", "CSV", ["depth"], ""),
            (kept["id"], "new", "CSV", ["station", "rainfall"], ""),
        )
        module = refresh_export
        with (
            patch.object(
                module.export, "read_records", return_value=[removed, kept]
            ),
            patch.object(
                module.export, "read_contents", return_value=contents
            ),
            private_io.locked_directory(self.root) as fd,
        ):
            module._write(self.cfg, fd, keep_current=False)

        self.assertEqual({kept["id"]}, self.downloaded())
        with gzip.open(module.offered(self.root)) as packed:
            (self.root / "catalog.sqlite").write_bytes(packed.read())
        program = (
            module.repository_root()
            / "skills/ckan-catalog/previous/catalog.py"
        )

        def read(*args):
            return json.loads(
                subprocess.check_output(
                    [sys.executable, "-I", "-B", program, *args, "--json"],
                    cwd=self.root,
                    timeout=30,
                )
            )

        [result] = read("search")["items"]
        item = read("show", result["ref"])
        self.assertEqual(kept["id"], item["id"])
        [file] = item["files"]
        self.assertEqual("data.csv", file["name"])
        self.assertEqual(["station", "rainfall"], file["columns_seen"])

    def test_download_is_synced_after_the_trailer_and_before_publication(self):
        self.set_window()
        self.run_cli()
        file = refresh_export.offered(self.root)
        events = []
        sync, replace_file = os.fsync, Path.replace

        def flush(fd):
            info = os.fstat(fd)
            if os.path.samestat(info, file.parent.stat()):
                self.assertTrue(file.exists())
                events.append("folder")
            elif os.path.samestat(info, file.with_suffix(".part").stat()):
                gzip.decompress(file.with_suffix(".part").read_bytes())
                events.append("archive")
            sync(fd)

        def publish(path, target):
            if target == file:
                events.append("rename")
            return replace_file(path, target)

        with (
            private_io.locked_directory(self.root) as fd,
            patch.object(os, "fsync", flush),
            patch.object(Path, "replace", publish),
        ):
            refresh_export._write(self.cfg, fd, keep_current=False)
        self.assertEqual(["archive", "rename", "folder"], events)

    def test_failed_gzip_trailer_keeps_the_old_download(self):
        self.set_window()
        self.run_cli()
        file = refresh_export.offered(self.root)
        before = file.read_bytes()
        close = gzip.GzipFile.close

        def fail_at_end(packed):
            output = packed.fileobj
            if output is None or output.name != str(file.with_suffix(".part")):
                close(packed)
                return
            write = output.write
            size = packed.size.to_bytes(4, "little")

            def write_trailer(data):
                if data == size:
                    raise OSError("trailer write failed")
                return write(data)

            with patch.object(output, "write", write_trailer):
                close(packed)

        with (
            private_io.locked_directory(self.root) as fd,
            patch.object(gzip.GzipFile, "close", fail_at_end),
            self.assertRaisesRegex(OSError, "trailer write failed"),
        ):
            refresh_export._write(self.cfg, fd, keep_current=False)
        self.assertEqual(before, file.read_bytes())

    def test_remove_download_before_writing_the_withdrawal_record(self):
        self.set_window()
        self.run_cli()
        module = refresh_export
        file = module.offered(self.root)
        record = file.with_name("made-from")
        original = Path.write_bytes

        def interrupt(path, data):
            if path == record:
                self.assertFalse(file.exists())
                raise OSError()
            return original(path, data)

        with (
            patch.object(Path, "write_bytes", interrupt),
            self.assertRaises(OSError),
        ):
            with private_io.locked_directory(self.root) as fd:
                module._write(self.cfg, fd, keep_current=False)
        self.assertFalse(file.exists())

    def test_export_deadline_follows_the_start(self):
        self.cfg["start"] = "07:30"
        self.set_window()
        self.wall = self.wall.replace(hour=7) + timedelta(minutes=74)
        file = self.root / "config"
        file.write_text(json.dumps(self.cfg))
        with (
            patch.object(refresh_export, "_write") as write,
            redirect_stderr(StringIO()) as errors,
        ):
            refresh_export.write(file, {"status": "refreshed"})
            write.assert_not_called()
            self.assertIn("TimeoutError", errors.getvalue())
            self.wall -= timedelta(seconds=1)
            refresh_export.write(file, {"status": "refreshed"})
            write.assert_called_once()

    def test_a_late_refresh_leaves_no_time_for_the_file(self):
        module = refresh_export
        config = self.root / "config"
        config.write_text(json.dumps({"root": str(self.root)}))
        older = module.offered(self.root)
        older.parent.mkdir(parents=True)
        older.touch()
        self.set_window(minute=74)
        self.wall -= timedelta(seconds=1)

        def read_slowly(content):
            self.wall += timedelta(seconds=1)
            return json.loads(content)

        with (
            patch.object(module, "_write") as write_file,
            patch.object(module, "strict_json", side_effect=read_slowly),
            redirect_stderr(StringIO()) as stderr,
        ):
            module.write(config, {"status": "refreshed"})
            write_file.assert_not_called()
            self.assertFalse(older.exists())
            self.wall -= timedelta(seconds=2)
            module.write(config, {"status": "refreshed"})
            self.wall += timedelta(hours=1)
            module.replace_outdated(config)
        self.assertEqual(2, write_file.call_count)
        self.assertEqual(
            "k3s_refresh_catalog_file_failed TimeoutError\n",
            stderr.getvalue(),
        )

    def test_an_unreadable_withdrawal_list_writes_no_file(self):
        self.use_patch(eligibility, "parse", side_effect=ValueError)
        self.set_window()
        with redirect_stderr(StringIO()) as stderr:
            code, result = self.run_cli()
        self.assertEqual((0, "refreshed"), (code, result["status"]))
        offered = refresh_export.offered(self.root)
        self.assertFalse(offered.exists())
        self.assertIn("k3s_refresh_catalog_file_failed", stderr.getvalue())

    def test_a_failed_catalog_file_keeps_the_refresh_result(self):
        exporter = refresh_export.export
        original = exporter.export
        self.use_patch(exporter, "export", side_effect=OSError)
        self.set_window()
        stderr = StringIO()
        with redirect_stderr(stderr):
            code, result = self.run_cli("--record-scheduled-result")
        self.assertEqual((0, "refreshed"), (code, result["status"]))
        record = json.loads((self.root / "last-run.json").read_bytes())
        self.assertEqual("refreshed", record["status"])
        with patch.object(
            refresh_status, "STATUS_FILE", self.root / "last-run.json"
        ):
            self.assertEqual(
                "refresh_catalog_file_failed", refresh_status.check()
            )
            since = refresh_status.last_refresh()["download_failed_since"]
            self.advance(3600)
            with redirect_stderr(StringIO()):
                refresh_export.replace_outdated(self.root / "config.json")
            self.assertEqual(
                since, refresh_status.last_refresh()["download_failed_since"]
            )
            exporter.export.side_effect = original
            refresh_export.replace_outdated(self.root / "config.json")
            self.assertTrue(refresh_export.offered(self.root).exists())
            self.assertEqual("ok", refresh_status.check())
        self.assertEqual(
            "k3s_refresh_catalog_file_failed OSError\n", stderr.getvalue()
        )

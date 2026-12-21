"""Real sealed metadata, private receipts and CLI contracts without Docker."""

from __future__ import annotations

import errno
import json
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest

from search.operations import cli, lifecycle, state
from search.operations.config import GPUConfig, ProductConfig
from search.operations.shared import persistent_usage
from search.operations.state import locked_state, operation
from tests.unit.operations.metadata.fixtures import keyset_page

pytestmark = pytest.mark.unit

REVISION = "a" * 40


def dataset():
    return {
        "id": "00000000-0000-4000-8000-000000000001",
        "name": "test-dataset",
        "title": "Public metadata",
        "private": False,
        "state": "active",
        "type": "dataset",
        "resources": [],
    }


class ProductLifecycleTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(
            prefix="depositar-product-lifecycle-"
        )
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.config = ProductConfig(
            2,
            self.root / "product",
            self.root / "api-models",
            self.root / "embedding-models",
            self.root / "reranker-models",
            GPUConfig("GPU-a", ("GPU-b", "GPU-c"), "GPU-d"),
        )
        self.rows, self.fetch_calls = [dataset()], 0
        self.addCleanup(patch.stopall)
        patch.object(lifecycle, "revision", return_value=REVISION).start()

    def fetch(self, after_id, rows, _deadline):
        self.fetch_calls += 1
        return keyset_page(self.rows, after_id, rows)

    def sync(self, **options):
        return lifecycle.sync_metadata(
            self.config, fetch=self.fetch, **options
        )

    def test_first_and_repeat_sync_do_not_invent_an_active_release(self):
        self.assertEqual(
            "not_initialized", lifecycle.status(self.config)["status"]
        )
        first, second = self.sync(), self.sync()
        self.assertEqual(8, self.fetch_calls)
        self.assertFalse(first["active_changed"])
        self.assertTrue(second["unchanged"])
        self.assertEqual(
            "previous_staged_metadata", second["comparison_baseline"]
        )
        value = lifecycle.status(self.config)
        self.assertEqual("staged", value["status"])
        self.assertFalse(value["runtime_verified"])
        self.assertEqual(REVISION, value["candidate"]["source_revision"])
        self.assertTrue(
            all(item["status"] == "staged" for item in value["operations"])
        )

    def test_download_failure_keeps_previous_candidate(self):
        first = self.sync()
        with self.assertRaises(ValueError):
            lifecycle.sync_metadata(
                self.config, fetch=lambda *args: {"count": 2, "results": []}
            )
        value = lifecycle.status(self.config)
        self.assertEqual(first["bundle_id"], value["candidate"]["bundle_id"])
        self.assertIn(
            "failed", {item["status"] for item in value["operations"]}
        )

    def test_invalid_profile_set_keeps_previous_candidate_for_sync(
        self,
    ):
        from search.operations.catalog import backend
        from search.operations.documents.sets import ProfileSetError

        first = self.sync()
        invalid = self.root / ("profile-set-" + "a" * 64 + ".json")
        invalid.write_bytes(b"{}")
        invalid.chmod(0o600)
        with (
            patch.object(
                backend, "prepare", side_effect=AssertionError("runtime")
            ),
            self.assertRaises(ProfileSetError),
        ):
            self.sync(profile_set=invalid)
        value = lifecycle.status(self.config)
        self.assertEqual(first["bundle_id"], value["candidate"]["bundle_id"])

    def test_profile_baseline_reaches_sync_without_candidate_loss(
        self,
    ):
        from search.operations.catalog import backend
        from search.operations.documents.sets import ProfileSetError
        from search.operations.metadata import sync as catalog_sync

        first = self.sync()
        baseline = Path(first["bundle_path"])
        previous = (self.config.state_root / "candidate.json").read_bytes()
        invalid = self.root / ("profile-set-" + "b" * 64 + ".json")
        invalid.write_bytes(b"{}")
        invalid.chmod(0o600)
        with (
            patch.object(
                catalog_sync, "sync", wraps=catalog_sync.sync
            ) as sync,
            patch.object(
                backend, "prepare", side_effect=AssertionError("runtime")
            ) as prepare,
        ):
            with self.assertRaises(ProfileSetError):
                self.sync(
                    profile_set=invalid,
                    profile_baseline_bundle=baseline,
                )
            sync.assert_called_once()
            self.assertEqual(invalid, sync.call_args.kwargs["profile_set"])
            self.assertEqual(
                baseline,
                sync.call_args.kwargs["profile_baseline_bundle"],
            )
            prepare.assert_not_called()
        self.assertEqual(
            previous,
            (self.config.state_root / "candidate.json").read_bytes(),
        )

    def test_config_identity_change_rejected_but_ttl_change_allowed(self):
        self.sync()
        with self.assertRaisesRegex(ValueError, "configuration_mismatch"):
            lifecycle.status(
                replace(self.config, api_model_root=self.root / "different")
            )
        self.assertEqual(
            "staged",
            lifecycle.status(replace(self.config, cache_ttl_seconds=60))[
                "status"
            ],
        )

    def test_unmarked_nonempty_directory_is_not_adopted(self):
        self.config.state_root.mkdir(mode=0o700)
        (self.config.state_root / "user-data").touch()
        with self.assertRaisesRegex(ValueError, "unmarked_nonempty"):
            self.sync()
        self.assertTrue((self.config.state_root / "user-data").is_file())

    def test_concurrent_operation_is_rejected(self):
        with locked_state(self.config, create=True):
            with self.assertRaisesRegex(ValueError, "busy"):
                with locked_state(self.config):
                    self.fail("second lock was accepted")

    def test_new_lock_fsync_failure_closes_descriptors_and_preserves_intent(
        self,
    ):
        self.config.state_root.mkdir(mode=0o700)
        original_open = os.open
        opened = []
        failure = OSError(errno.EIO, "synthetic directory fsync failure")

        def open_file(name, *arguments, **options):
            descriptor = original_open(name, *arguments, **options)
            if name == "operations.lock":
                opened.append((descriptor, options["dir_fd"]))
            return descriptor

        try:
            with (
                patch("search.operations.state.os.open", new=open_file),
                patch(
                    "search.operations.state.os.fsync", side_effect=failure
                ) as fsync,
                self.assertRaises(OSError) as raised,
            ):
                with locked_state(self.config, create=True):
                    self.fail("failed lock synchronization entered the body")
            self.assertIs(raised.exception, failure)
            self.assertEqual(len(opened), 1)
            lock_fd, root_fd = opened[0]
            fsync.assert_called_once_with(root_fd)
            self.assertEqual(
                {path.name for path in self.config.state_root.iterdir()},
                {"operations.lock"},
            )
            self.assertEqual(
                (self.config.state_root / "operations.lock").read_bytes(), b""
            )
            for descriptor in (root_fd, lock_fd):
                with self.subTest(descriptor=descriptor):
                    with self.assertRaises(OSError) as closed:
                        os.fstat(descriptor)
                    self.assertEqual(closed.exception.errno, errno.EBADF)
        finally:
            # The regression must also clean up its own FD on the old code.
            for descriptor, _ in opened:
                try:
                    os.fstat(descriptor)
                except OSError as error:
                    self.assertEqual(error.errno, errno.EBADF)
                else:
                    os.close(descriptor)

    def test_started_receipt_requires_crash_recovery(self):
        with locked_state(self.config, create=True) as store:
            store.write(
                "op-" + "a" * 32 + ".json",
                {
                    "schema_version": 1,
                    "operation": "sync",
                    "source_revision": REVISION,
                    "status": "started",
                    "active_changed": False,
                },
            )
        self.assertEqual(
            "recovery_required", lifecycle.status(self.config)["status"]
        )
        with self.assertRaisesRegex(ValueError, "recovery_required"):
            self.sync()

    def test_marker_admission_preserves_create_values_and_missing_policy(self):
        open_directory = state.private_io.open_directory
        for index, create in enumerate((True, 1, "create", False, 0, "")):
            config = replace(
                self.config, state_root=self.root / f"marker-{index}"
            )
            if not create:
                config.state_root.mkdir(mode=0o700)
                (config.state_root / "operations.lock").touch(mode=0o600)
            with (
                self.subTest(create=create),
                patch.object(
                    state.private_io, "open_directory", wraps=open_directory
                ) as opened,
            ):
                if create:
                    with locked_state(config, create=create) as store:
                        self.assertEqual(
                            store.read("product.json"), state._marker(config)
                        )
                else:
                    with self.assertRaisesRegex(
                        ValueError, "^product_state_unmarked_nonempty$"
                    ):
                        with locked_state(config, create=create):
                            self.fail("missing marker was accepted")
                self.assertIs(opened.call_args.kwargs["create"], create)

    def test_malformed_markers_are_not_replaced_or_accepted(self):
        for index, marker in enumerate((None, [], {}, {"schema_version": 1})):
            config = replace(
                self.config, state_root=self.root / f"malformed-{index}"
            )
            with locked_state(config, create=True) as store:
                store.write("product.json", marker, replace=True)
            path = config.state_root / "product.json"
            before = path.read_bytes()
            with (
                self.subTest(marker=marker),
                self.assertRaisesRegex(
                    ValueError, "^product_state_configuration_mismatch$"
                ),
            ):
                with locked_state(config):
                    self.fail("malformed marker was accepted")
            self.assertEqual(path.read_bytes(), before)
        with locked_state(self.config, create=True) as store:
            marker = state._marker(self.config)
            marker["schema_version"] = True
            store.write("product.json", marker, replace=True)
        with self.assertRaisesRegex(ValueError, "configuration_mismatch"):
            with locked_state(self.config):
                self.fail("bool schema version was accepted as an integer")

    def test_operation_name_is_checked_before_history_or_intent(self):
        with locked_state(self.config, create=True) as store:
            for name, kind, message in (
                ("install", ValueError, "product_operation_invalid"),
                (None, ValueError, "product_operation_invalid"),
                ([], TypeError, "unhashable type: 'list'"),
            ):
                with (
                    self.subTest(name=name),
                    patch.object(state, "operation_receipts") as receipts,
                    patch.object(state.uuid, "uuid4") as identity,
                    patch.object(store, "write") as write,
                    self.assertRaises(kind) as raised,
                ):
                    with operation(store, name, REVISION):
                        self.fail("invalid operation entered the body")
                self.assertEqual(raised.exception.args, (message,))
                receipts.assert_not_called()
                identity.assert_not_called()
                write.assert_not_called()

    def test_operation_history_validation_and_retention_precede_recovery(self):
        cases = (
            (("started", None), "product_operation_receipt_invalid"),
            (("started", "staged"), "product_operation_retention_limit"),
            (("started",), "product_operation_recovery_required"),
        )
        for index, (statuses, expected) in enumerate(cases):
            config = replace(
                self.config, state_root=self.root / f"history-{index}"
            )
            with locked_state(config, create=True) as store:
                for number, status in enumerate(statuses, 1):
                    value = {
                        "schema_version": 1,
                        "operation": "sync",
                        "source_revision": REVISION,
                        "status": status,
                        "active_changed": False,
                    }
                    store.write(
                        "op-" + str(number) * 32 + ".json",
                        [] if status is None else value,
                    )
                with (
                    self.subTest(statuses=statuses),
                    patch.object(state, "MAX_OPERATIONS", 2),
                    patch.object(state.uuid, "uuid4") as identity,
                    patch.object(store, "write") as write,
                    self.assertRaisesRegex(ValueError, "^" + expected + "$"),
                ):
                    with operation(store, "sync", REVISION):
                        self.fail("refused history entered the body")
                identity.assert_not_called()
                write.assert_not_called()

    def test_uuid_and_initial_write_errors_do_not_enter_the_yield_catch(self):
        with locked_state(self.config, create=True) as store:
            for phase in ("uuid", "write"):
                failure = OSError(errno.EIO, "synthetic intent failure")
                prior = object()
                store._activation_changed = prior
                with (
                    self.subTest(phase=phase),
                    patch.object(state.uuid, "uuid4") as identity,
                    patch.object(store, "write") as write,
                    self.assertRaises(OSError) as raised,
                ):
                    identity.return_value.hex = "f" * 32
                    if phase == "uuid":
                        identity.side_effect = failure
                    else:
                        write.side_effect = failure
                    with operation(store, "activate-gateway", REVISION):
                        self.fail("failed intent entered the body")
                self.assertIs(raised.exception, failure)
                if phase == "uuid":
                    write.assert_not_called()
                    self.assertIs(store._activation_changed, prior)
                else:
                    write.assert_called_once()
                    self.assertEqual(
                        write.call_args.args[1]["status"], "started"
                    )
                    self.assertIs(store._activation_changed, False)

    def test_operation_preserves_name_subclass_and_revision_identity(self):
        class Name(str):
            pass

        name, revision = Name("sync"), object()
        with locked_state(self.config, create=True) as store:
            with patch.object(store, "write") as write:
                with operation(store, name, revision) as outcome:
                    outcome["bundle_id"] = "c" * 64
            self.assertEqual(write.call_count, 2)
            for call, status in zip(
                write.call_args_list, ("started", "staged")
            ):
                value = call.args[1]
                self.assertIs(value["operation"], name)
                self.assertIs(value["source_revision"], revision)
                self.assertEqual(value["status"], status)

    def test_interruption_preserves_started_intent_and_releases_the_lock(self):
        failure = KeyboardInterrupt("synthetic interruption")
        with self.assertRaises(KeyboardInterrupt) as raised:
            with locked_state(self.config, create=True) as store:
                with operation(store, "sync", REVISION):
                    raise failure
        self.assertIs(raised.exception, failure)
        with locked_state(self.config) as store:
            receipts = state.operation_receipts(store)
            self.assertEqual(len(receipts), 1)
            self.assertEqual(receipts[0]["status"], "started")
            self.assertNotIn("error_type", receipts[0])
            with self.assertRaisesRegex(ValueError, "recovery_required"):
                with operation(store, "sync", REVISION):
                    self.fail("interrupted intent was ignored")

    def test_linked_private_records_are_rejected(self):
        self.sync()
        candidate = self.config.state_root / "candidate.json"
        os.link(candidate, self.root / "hardlink")
        with self.assertRaisesRegex(ValueError, "file_unsafe"):
            lifecycle.status(self.config)

    def test_fifo_receipt_is_rejected_without_open_blocking(self):
        with locked_state(self.config, create=True) as store:
            os.mkfifo(self.config.state_root / "fifo.json", mode=0o600)
            with self.assertRaisesRegex(ValueError, "file_unsafe"):
                store.read("fifo.json")

    def test_state_write_fsyncs_file_and_directory(self):
        with locked_state(self.config, create=True) as store:
            with patch(
                "search.operations.state.os.fsync", wraps=os.fsync
            ) as fsync:
                store.write("test.json", {"value": 1})
            self.assertGreaterEqual(fsync.call_count, 2)
            self.assertEqual({"value": 1}, store.read("test.json"))
            with self.assertRaises(FileExistsError):
                store.write("test.json", {"value": 2})
            self.assertEqual({"value": 1}, store.read("test.json"))

    def test_receipt_budget_rejects_new_intent_before_running_operation(self):
        with (
            locked_state(self.config, create=True) as store,
            patch.object(persistent_usage, "RECEIPT_BYTES", 1),
            self.assertRaisesRegex(
                ValueError, "product_operation_retention_limit"
            ),
            state.operation(store, "sync", REVISION),
        ):
            self.fail("operation ran without room for its receipt")
        self.assertFalse(any(self.config.state_root.glob("op-*")))

    def test_abandoned_receipt_temporary_counts_against_locked_budget(self):
        with locked_state(self.config, create=True) as store:
            pending = store.root / ".record-interrupted"
            pending.write_bytes(b"x" * 256)
            with (
                patch.object(
                    persistent_usage, "RECEIPT_BYTES", 2 * state.MAX_BYTES
                ),
                self.assertRaisesRegex(
                    ValueError, "product_operation_retention_limit"
                ),
                state.operation(store, "sync", REVISION),
            ):
                self.fail("operation ran with unbudgeted receipt bytes")
            self.assertFalse(any(self.config.state_root.glob("op-*")))

    def test_sync_failure_companion_counts_against_locked_receipt_budget(self):
        with locked_state(self.config, create=True) as store:
            store.write(
                state.sync_failure_name("a" * 32), {"schema_version": 1}
            )
            with (
                patch.object(
                    persistent_usage, "RECEIPT_BYTES", 2 * state.MAX_BYTES
                ),
                self.assertRaisesRegex(
                    ValueError, "product_operation_retention_limit"
                ),
                state.operation(store, "sync", REVISION),
            ):
                self.fail("operation ran with an unbudgeted failure record")

    def test_non_object_operation_receipt_is_rejected(self):
        with locked_state(self.config, create=True) as store:
            store.write("op-" + "a" * 32 + ".json", [])
        with self.assertRaisesRegex(ValueError, "receipt_invalid"):
            lifecycle.status(self.config)

    def test_changed_directory_identity_is_rejected(self):
        with locked_state(self.config, create=True) as store:
            old = self.config.state_root.with_name("old-state")
            self.config.state_root.rename(old)
            self.config.state_root.mkdir(mode=0o700)
            with self.assertRaisesRegex(ValueError, "directory_changed"):
                store.write("test.json", {})

    def test_preoperation_source_change_leaves_staged_state_intact(self):
        for action in (
            lifecycle.prepare_query,
            lifecycle.start_index,
            lifecycle.build_catalog_images,
        ):
            with self.subTest(action=action.__name__):
                config = replace(
                    self.config, state_root=self.root / action.__name__
                )
                lifecycle.sync_metadata(config, fetch=self.fetch)
                previous = lifecycle.status(config)
                with (
                    patch.object(
                        lifecycle, "revision", side_effect=[REVISION, "b" * 40]
                    ),
                    self.assertRaisesRegex(
                        ValueError, "^product_invocation_source_changed$"
                    ),
                ):
                    action(config)
                current = lifecycle.status(config)
                self.assertEqual("staged", current["status"])
                self.assertEqual(previous["operations"], current["operations"])
                self.assertEqual(previous["candidate"], current["candidate"])

    def test_dirty_source_does_not_invent_a_sealed_revision(self):
        patch.stopall()
        from subprocess import CompletedProcess

        with patch(
            "search.operations.shared.source_identity.subprocess.run",
            side_effect=[
                CompletedProcess([], 0, REVISION + "\n"),
                CompletedProcess([], 0, " M search/operations/lifecycle.py\n"),
            ],
        ):
            with self.assertRaisesRegex(ValueError, "source_dirty"):
                lifecycle.revision()

    def test_duplicate_json_fields_are_rejected(self):
        self.sync()
        path = self.config.state_root / "candidate.json"
        path.write_text('{"schema_version":1,"schema_version":1}')
        with self.assertRaisesRegex(ValueError, "duplicate_key"):
            lifecycle.status(self.config)

    def test_private_state_json_uses_utf8_and_preserves_fixed_parse_errors(
        self,
    ):
        with locked_state(self.config, create=True) as store:
            value = {"title": "海洋資料"}
            store.write("record.json", value)
            self.assertEqual(value, store.read("record.json"))
            path = self.config.state_root / "record.json"
            for raw, expected in (
                (b'{"value":1,"value":2}', "product_state_duplicate_key"),
                (b'{"value":NaN}', "product_state_nonfinite"),
                (b'{"value":Infinity}', "product_state_nonfinite"),
                (b'{"value":-Infinity}', "product_state_nonfinite"),
            ):
                path.write_bytes(raw)
                with (
                    self.subTest(raw=raw),
                    self.assertRaisesRegex(ValueError, "^" + expected + "$"),
                ):
                    store.read("record.json")
            for raw in (
                b'{"value":"\xff"}',
                json.dumps(value, ensure_ascii=False).encode("utf-16"),
                json.dumps(value, ensure_ascii=False).encode("utf-32"),
                json.dumps(value, ensure_ascii=False).encode("utf-8-sig"),
            ):
                path.write_bytes(raw)
                with self.subTest(raw=raw[:8]), self.assertRaises(ValueError):
                    store.read("record.json")
            path.write_bytes(b'{"value":0}')
            with (
                patch(
                    "search.operations.state.strict_json",
                    side_effect=RecursionError,
                ),
                self.assertRaises(RecursionError),
            ):
                store.read("record.json")
            path.write_bytes(b'{"value":"over the byte cap"}')
            with patch("search.operations.state.MAX_BYTES", 8):
                with self.assertRaisesRegex(ValueError, "file_size_invalid"):
                    store.read("record.json")

    def test_unimplemented_operations_cannot_start_or_form_receipts(
        self,
    ):
        from search.operations.state import operation_receipts

        with locked_state(self.config, create=True) as store:
            for name in ("install", "update"):
                before = set(os.listdir(store.fd))
                with (
                    self.subTest(operation=name),
                    self.assertRaisesRegex(
                        ValueError, "^product_operation_invalid$"
                    ),
                ):
                    with operation(store, name, REVISION):
                        self.fail("unimplemented operation started")
                self.assertEqual(before, set(os.listdir(store.fd)))
                receipt = "op-" + "a" * 32 + ".json"
                store.write(
                    receipt,
                    {
                        "schema_version": 1,
                        "operation": name,
                        "source_revision": REVISION,
                        "status": "staged",
                        "active_changed": False,
                    },
                )
                with (
                    self.subTest(receipt_operation=name),
                    self.assertRaisesRegex(
                        ValueError, "^product_operation_receipt_invalid$"
                    ),
                ):
                    operation_receipts(store)
                os.unlink(receipt, dir_fd=store.fd)

    def test_failed_operation_never_records_exception_message(self):
        with locked_state(self.config, create=True) as store:
            with self.assertRaises(ValueError):
                with operation(store, "sync", REVISION):
                    raise ValueError("secret-value-do-not-log")
        raw = "".join(
            path.read_text()
            for path in self.config.state_root.glob("op-*.json")
        )
        self.assertNotIn("secret-value", raw)
        self.assertEqual("failed", json.loads(raw)["status"])

    def test_cli_requires_baseline_path_and_manifest_pair(self):
        with (
            patch(
                "search.operations.config.load_config",
                return_value=self.config,
            ),
            patch.object(lifecycle, "sync_metadata") as sync,
            patch("builtins.print"),
        ):
            self.assertEqual(
                1,
                cli.main(
                    [
                        "--config",
                        "/unused/config.json",
                        "sync",
                        "--baseline-bundle",
                        "/bundle",
                    ]
                ),
            )
        sync.assert_not_called()

    def test_cli_does_not_offer_unimplemented_install_or_publish(self):
        with self.assertRaises(SystemExit), patch("sys.stderr"):
            cli.parser().parse_args(["--config", "/config.json", "install"])

    def test_prepare_secrets_reuses_private_key_without_metadata(self):
        from search.operations.deployment import credentials

        with patch.object(
            credentials, "require_clean_revision", return_value=REVISION
        ):
            first = lifecycle.prepare_secrets(self.config)
            original = (
                self.config.state_root / "secrets/api_key"
            ).read_bytes()
            second = lifecycle.prepare_secrets(self.config)
        self.assertFalse(first["api_key_reused"])
        self.assertTrue(second["api_key_reused"])
        self.assertEqual(
            original, (self.config.state_root / "secrets/api_key").read_bytes()
        )
        state = lifecycle.status(self.config)
        self.assertIsNone(state["candidate"])
        self.assertEqual(2, len(state["operations"]))
        self.assertTrue(
            all(
                row["operation"] == "prepare-secrets"
                and row["status"] == "staged"
                for row in state["operations"]
            )
        )

    def test_prepare_secrets_retains_product_lock_and_started_receipt(self):
        from search.operations.deployment import credentials

        def prepare(config, store, revision, **options):
            self.assertIs(config, self.config)
            self.assertEqual(REVISION, revision)
            self.assertEqual(
                {"repo_root": lifecycle.ROOT, "runner": None}, options
            )
            with self.assertRaisesRegex(ValueError, "busy"):
                with locked_state(config):
                    self.fail("secret creation did not retain product lock")
            self.assertEqual(
                "started",
                json.loads(next(store.root.glob("op-*.json")).read_text())[
                    "status"
                ],
            )
            return {"status": "secrets-ready", "active_changed": False}

        with patch.object(credentials, "prepare_api_key", side_effect=prepare):
            self.assertEqual(
                "secrets-ready",
                lifecycle.prepare_secrets(self.config)["status"],
            )

    def test_prepare_secrets_failure_keeps_private_intent_and_failed_operation(
        self,
    ):
        from search.operations.deployment import credentials

        with (
            patch.object(
                credentials, "require_clean_revision", return_value=REVISION
            ),
            patch.object(credentials.secrets, "token_hex", return_value="bad"),
            self.assertRaises(credentials.CredentialError),
        ):
            lifecycle.prepare_secrets(self.config)
        value = lifecycle.status(self.config)
        self.assertEqual("failed", value["operations"][0]["status"])
        self.assertEqual(
            {credentials.STARTED},
            set(os.listdir(self.config.state_root / "secrets")),
        )

    def test_success_history_blocks_key_regeneration_after_anchor_loss(
        self,
    ):
        from search.operations.deployment import credentials

        with patch.object(
            credentials, "require_clean_revision", return_value=REVISION
        ):
            lifecycle.prepare_secrets(self.config)
            saved = self.root / "saved-secrets"
            (self.config.state_root / "secrets").rename(saved)
            (self.config.state_root / credentials.ANCHOR).unlink()
            with (
                patch.object(credentials.secrets, "token_hex") as generate,
                self.assertRaisesRegex(
                    credentials.CredentialError, "recovery_required"
                ),
            ):
                lifecycle.prepare_secrets(self.config)
            generate.assert_not_called()
        self.assertTrue((saved / credentials.KEY).exists())
        self.assertFalse((self.config.state_root / "secrets").exists())
        self.assertEqual(
            {"staged", "failed"},
            {
                row["status"]
                for row in lifecycle.status(self.config)["operations"]
            },
        )

    def test_query_preparation_requires_bound_candidate_and_product_lock(self):
        from search.operations.catalog import query

        plan = self.stage_index_plan()

        def prepare(config, actual_plan, **options):
            self.assertIs(config, self.config)
            self.assertEqual(plan, actual_plan)
            self.assertEqual(
                {"repo_root": lifecycle.ROOT, "runner": None}, options
            )
            with self.assertRaisesRegex(ValueError, "busy"):
                with locked_state(config):
                    self.fail("query preparation did not retain product lock")
            return {"status": "query-ready", "active_changed": False}

        with patch.object(query, "provision", side_effect=prepare):
            self.assertEqual(
                "query-ready", lifecycle.prepare_query(self.config)["status"]
            )
        value = lifecycle.status(self.config)
        self.assertFalse(value["runtime_verified"])
        self.assertEqual(
            "query-ready",
            json.loads(
                (self.config.state_root / "query-candidate.json").read_text()
            )["status"],
        )
        self.assertIn(
            "prepare-query",
            {item["operation"] for item in value["operations"]},
        )

    def stage_candidate_from(self, staged_revision):
        plan = self.stage_index_plan()
        with locked_state(self.config) as store:
            candidate = store.read("candidate.json")
            candidate["source_revision"] = staged_revision
            store.write("candidate.json", candidate, replace=True)
        return plan

    def test_receipt_rejects_forged_candidate_source_revision(self):
        self.stage_index_plan()
        for forged in (REVISION, "B" * 40, 7):
            with (
                self.subTest(forged=forged),
                locked_state(self.config) as store,
            ):
                name = "op-" + "f" * 32 + ".json"
                store.write(
                    name,
                    {
                        "schema_version": 1,
                        "operation": "start-release",
                        "source_revision": REVISION,
                        "status": "staged",
                        "active_changed": False,
                        "candidate_source_revision": forged,
                    },
                    replace=True,
                )
                with self.assertRaisesRegex(
                    ValueError, "product_operation_receipt_invalid"
                ):
                    state.operation_receipts(store)

    def test_vector_failure_receipt_keeps_only_reviewed_error_codes(self):
        from search.operations.catalog.policy import (
            RuntimeError as CatalogRuntimeError,
        )

        code = "catalog_direct_index_schema_mismatch"
        with locked_state(self.config, create=True) as store:
            for reason in (code, "private-response-not-for-output"):
                with (
                    self.assertRaises(CatalogRuntimeError),
                    state.operation(store, "build-vectors", REVISION),
                ):
                    raise CatalogRuntimeError(reason)
            receipts = state.operation_receipts(store)
            self.assertEqual(2, len(receipts))
            self.assertTrue(all(row["status"] == "failed" for row in receipts))
            self.assertCountEqual(
                [code, None], [row.get("error_code") for row in receipts]
            )

    def test_non_activation_receipt_cannot_claim_changed_pointer(self):
        self.stage_index_plan()
        with (
            locked_state(self.config) as store,
            operation(store, "prepare-gateway", REVISION) as outcome,
        ):
            outcome["active_changed"] = True
        with self.assertRaisesRegex(ValueError, "operation_receipt_invalid"):
            lifecycle.status(self.config)

    def test_query_failure_never_publishes_candidate_or_success_receipt(self):
        from search.operations.catalog import query

        self.stage_index_plan()
        with (
            patch.object(
                query,
                "provision",
                side_effect=ValueError("query_not_verified"),
            ),
            self.assertRaises(ValueError),
        ):
            lifecycle.prepare_query(self.config)
        self.assertFalse(
            (self.config.state_root / "query-candidate.json").exists()
        )
        self.assertIn(
            "failed",
            {
                item["status"]
                for item in lifecycle.status(self.config)["operations"]
            },
        )

    def test_new_cli_commands_dispatch_without_exposing_public_install(self):
        for command, action in (
            ("prepare-secrets", "prepare_secrets"),
            ("build-catalog-images", "build_catalog_images"),
            ("prepare-query", "prepare_query"),
        ):
            with (
                self.subTest(command=command),
                patch(
                    "search.operations.config.load_config",
                    return_value=self.config,
                ),
                patch.object(
                    lifecycle, action, return_value={"status": "staged"}
                ) as execute,
                patch("builtins.print"),
            ):
                self.assertEqual(
                    0, cli.main(["--config", "/config.json", command])
                )
                execute.assert_called_once_with(self.config)

    def test_prebuilt_start_cli_reads_only_a_private_receipt(self):
        receipt = self.root / "images.json"
        receipt.write_text('{"schema_version":1}\n')
        receipt.chmod(0o600)
        with (
            patch(
                "search.operations.config.load_config",
                return_value=self.config,
            ),
            patch.object(
                lifecycle, "start_index", return_value={"status": "running"}
            ) as start,
            patch("builtins.print"),
        ):
            self.assertEqual(
                0,
                cli.main(
                    [
                        "--config",
                        "/config.json",
                        "start-index",
                        "--prebuilt-images",
                        str(receipt),
                    ]
                ),
            )
        start.assert_called_once_with(
            self.config, prebuilt_images={"schema_version": 1}
        )
        for unsafe in ("images.json", str(self.root / "link.json")):
            with self.subTest(path=unsafe):
                if unsafe.endswith("link.json"):
                    (self.root / "link.json").symlink_to(receipt)
                with (
                    patch(
                        "search.operations.config.load_config",
                        return_value=self.config,
                    ),
                    patch.object(lifecycle, "start_index") as rejected,
                    patch("builtins.print"),
                ):
                    self.assertEqual(
                        1,
                        cli.main(
                            [
                                "--config",
                                "/config.json",
                                "start-index",
                                "--prebuilt-images",
                                unsafe,
                            ]
                        ),
                    )
                rejected.assert_not_called()

    def test_prebuilt_cli_rejects_deep_json_without_traceback_or_start(self):
        receipt = self.root / "deep.json"
        receipt.write_text("[" * 2000 + "]" * 2000)
        receipt.chmod(0o600)
        with (
            patch(
                "search.operations.config.load_config",
                return_value=self.config,
            ),
            patch.object(lifecycle, "start_index") as start,
            patch("builtins.print") as output,
        ):
            self.assertEqual(
                1,
                cli.main(
                    [
                        "--config",
                        "/config.json",
                        "start-index",
                        "--prebuilt-images",
                        str(receipt),
                    ]
                ),
            )
        start.assert_not_called()
        self.assertEqual(
            "product_operation_failed",
            json.loads(output.call_args.args[0])["code"],
        )

    def test_prebuilt_cli_rejects_nested_objects_and_nonobject_receipts(self):
        receipt = self.root / "invalid-receipt.json"
        for raw in (
            '{"nested":' * 32 + "{}" + "}" * 32,
            "[]",
            "true",
            '"private-response-not-for-output"',
        ):
            with self.subTest(raw=raw):
                receipt.write_text(raw)
                receipt.chmod(0o600)
                with (
                    patch(
                        "search.operations.config.load_config",
                        return_value=self.config,
                    ),
                    patch.object(lifecycle, "start_index") as start,
                    patch("builtins.print") as output,
                ):
                    self.assertEqual(
                        1,
                        cli.main(
                            [
                                "--config",
                                "/config.json",
                                "start-index",
                                "--prebuilt-images",
                                str(receipt),
                            ]
                        ),
                    )
                start.assert_not_called()
                printed = output.call_args.args[0]
                self.assertNotIn("private-response-not-for-output", printed)
                self.assertEqual(
                    "product_operation_failed", json.loads(printed)["code"]
                )

    def test_cli_sanitizes_query_protocol_failures_without_traceback_or_body(
        self,
    ):
        from search.catalog.errors import ProtocolError

        with (
            patch(
                "search.operations.config.load_config",
                return_value=self.config,
            ),
            patch.object(
                lifecycle,
                "prepare_query",
                side_effect=ProtocolError("private-response-not-for-output"),
            ),
            patch("builtins.print") as output,
        ):
            self.assertEqual(
                1, cli.main(["--config", "/config.json", "prepare-query"])
            )
        printed = output.call_args.args[0]
        self.assertNotIn("private-response-not-for-output", printed)
        self.assertEqual(
            "product_operation_failed", json.loads(printed)["code"]
        )

    def test_cli_reports_fixed_codes_without_rendering_exceptions(
        self,
    ):
        from search.operations.catalog.access import AccessError
        from search.operations.catalog.policy import (
            RuntimeError as CatalogRuntimeError,
        )
        from search.operations.catalog.projection import ProjectionError

        for error, code in (
            (
                AccessError("catalog_access_permissions_changed"),
                "catalog_access_permissions_changed",
            ),
            (
                ProjectionError("catalog_projection_mapping_changed"),
                "catalog_projection_mapping_changed",
            ),
            (
                ProjectionError("catalog_projection_resource_context_changed"),
                "catalog_projection_resource_context_changed",
            ),
            *(
                (CatalogRuntimeError(code), code)
                for code in (
                    "catalog_runtime_network_peers_changed",
                    "catalog_direct_index_schema_mismatch",
                    "catalog_query_runtime_changed",
                    "catalog_vector_inputs_changed",
                )
            ),
        ):
            with self.subTest(error_type=type(error).__name__):
                with (
                    patch(
                        "search.operations.config.load_config",
                        return_value=self.config,
                    ),
                    patch.object(
                        lifecycle, "prepare_query", side_effect=error
                    ),
                    patch.object(
                        type(error),
                        "__str__",
                        side_effect=AssertionError(
                            "exception text must not be rendered"
                        ),
                    ) as render,
                    patch("builtins.print") as output,
                ):
                    self.assertEqual(
                        1,
                        cli.main(
                            ["--config", "/config.json", "prepare-query"]
                        ),
                    )
                render.assert_not_called()
                self.assertEqual(
                    {
                        "schema_version": 1,
                        "status": "failed",
                        "code": "product_operation_failed",
                        "error_type": type(error).__name__,
                        "active_changed": False,
                        "error_code": code,
                    },
                    json.loads(output.call_args.args[0]),
                )
                self.assertIs(cli.sys.stderr, output.call_args.kwargs["file"])

    def test_cli_rejects_spoofed_operator_diagnostics_without_rendering_values(
        self,
    ):
        from search.operations.catalog.access import AccessError
        from search.operations.catalog.policy import (
            RuntimeError as CatalogRuntimeError,
        )
        from search.operations.catalog.projection import ProjectionError

        class AccessSubclass(AccessError):
            pass

        class ProjectionSubclass(ProjectionError):
            pass

        class CatalogRuntimeSubclass(CatalogRuntimeError):
            pass

        class PrivateDiagnostic:
            def __str__(self):
                raise AssertionError("private diagnostic must not be rendered")

        class DiagnosticString(str):
            def __hash__(self):
                raise AssertionError("nonliteral string must not be inspected")

            def __str__(self):
                raise AssertionError("nonliteral string must not be rendered")

        spoofed_access_error = type("AccessError", (ValueError,), {})
        spoofed_runtime_error = type("RuntimeError", (ValueError,), {})
        errors = (
            ValueError("catalog_access_permissions_changed"),
            spoofed_access_error("catalog_access_permissions_changed"),
            AccessSubclass("catalog_access_permissions_changed"),
            ProjectionSubclass("catalog_projection_mapping_changed"),
            AccessError("catalog_access_private-response-not-for-output"),
            ProjectionError(
                "catalog_projection_private-response-not-for-output"
            ),
            AccessError(
                "catalog_access_permissions_changed",
                "private-response-not-for-output",
            ),
            ProjectionError(),
            AccessError(PrivateDiagnostic()),
            ProjectionError(
                DiagnosticString("catalog_projection_mapping_changed")
            ),
            ValueError("catalog_runtime_not_healthy"),
            spoofed_runtime_error("catalog_runtime_not_healthy"),
            CatalogRuntimeSubclass("catalog_runtime_not_healthy"),
            CatalogRuntimeError(
                "catalog_admin_private-response-not-for-output"
            ),
            CatalogRuntimeError(
                "catalog_runtime_not_healthy", "private-value"
            ),
            CatalogRuntimeError(
                DiagnosticString("catalog_runtime_not_healthy")
            ),
            CatalogRuntimeError(PrivateDiagnostic()),
            CatalogRuntimeError(),
        )
        for position, error in enumerate(errors):
            with self.subTest(position=position):
                with (
                    patch(
                        "search.operations.config.load_config",
                        return_value=self.config,
                    ),
                    patch.object(
                        lifecycle, "prepare_query", side_effect=error
                    ),
                    patch("builtins.print") as output,
                ):
                    self.assertEqual(
                        1,
                        cli.main(
                            ["--config", "/config.json", "prepare-query"]
                        ),
                    )
                printed = output.call_args.args[0]
                self.assertNotIn("private-response-not-for-output", printed)
                self.assertEqual(
                    {
                        "schema_version": 1,
                        "status": "failed",
                        "code": "product_operation_failed",
                        "error_type": type(error).__name__,
                        "active_changed": False,
                    },
                    json.loads(printed),
                )

    def test_cli_dispatches_vector_budget_and_checkpoint_has_nonzero_exit(
        self,
    ):
        for result_status, expected_exit in (
            ("checkpoint", 2),
            ("vectors-complete", 0),
        ):
            with self.subTest(status=result_status):
                with (
                    patch(
                        "search.operations.config.load_config",
                        return_value=self.config,
                    ),
                    patch.object(
                        lifecycle,
                        "build_vectors",
                        return_value={"status": result_status},
                    ) as build,
                    patch("builtins.print"),
                ):
                    self.assertEqual(
                        expected_exit,
                        cli.main(
                            [
                                "--config",
                                "/config.json",
                                "build-vectors",
                                "--max-passes",
                                "2",
                                "--wall-seconds",
                                "4800",
                            ]
                        ),
                    )
                build.assert_called_once_with(
                    self.config,
                    max_passes=2,
                    wall_seconds=4800,
                    expected_inputs_sha256=None,
                )

    def stage_index_plan(self):
        candidate = self.sync()
        plan = {
            "schema_version": 1,
            "revision": REVISION,
            "bundle_path": candidate["bundle_path"],
            "manifest_sha256": candidate["manifest_sha256"],
            "document_count": candidate["document_count"],
        }
        with locked_state(self.config) as store:
            store.write("index-candidate.json", plan)
        return plan

    def test_start_index_binds_candidate_and_keeps_active_unchanged(
        self,
    ):
        from search.operations.catalog import runtime as catalog_runtime

        plan = self.stage_index_plan()
        with patch.object(
            catalog_runtime, "start", return_value={"status": "running"}
        ) as start:
            lifecycle.start_index(self.config)
        start.assert_called_once_with(
            self.config, plan, repo_root=lifecycle.ROOT, runner=None
        )
        value = lifecycle.status(self.config)
        self.assertFalse(value["runtime_verified"])
        self.assertTrue(
            all(
                item["active_changed"] is False for item in value["operations"]
            )
        )
        self.assertEqual(
            {"sync", "start-index"},
            {item["operation"] for item in value["operations"]},
        )

    def test_catalog_build_and_prebuilt_start_keep_candidate_and_lock(
        self,
    ):
        from search.operations.catalog import runtime as catalog_runtime

        plan = self.stage_index_plan()
        receipt = {"schema_version": 1, "project": "sealed-project"}

        def build(config, actual_plan, **options):
            self.assertEqual(self.config, config)
            self.assertEqual(plan, actual_plan)
            with self.assertRaisesRegex(ValueError, "busy"):
                with locked_state(config):
                    self.fail("catalog image build released product lock")
            return {"status": "images_staged", "services_started": False}

        with (
            patch.object(catalog_runtime, "stage_images", side_effect=build),
            patch.object(
                catalog_runtime, "start", return_value={"status": "running"}
            ) as start,
        ):
            lifecycle.build_catalog_images(self.config)
            lifecycle.start_index(self.config, prebuilt_images=receipt)
        start.assert_called_once_with(
            self.config,
            plan,
            repo_root=lifecycle.ROOT,
            runner=None,
            prebuilt_images=receipt,
        )

    def test_missing_plan_is_not_automatically_prepared_or_started(self):
        from search.operations.catalog import backend as catalog_backend
        from search.operations.catalog import runtime as catalog_runtime

        self.sync()
        with (
            patch.object(catalog_backend, "prepare") as prepare,
            patch.object(catalog_runtime, "start") as start,
            self.assertRaises(FileNotFoundError),
        ):
            lifecycle.start_index(self.config)
        prepare.assert_not_called()
        start.assert_not_called()
        self.assertFalse(
            (self.config.state_root / "index-candidate.json").exists()
        )

    def test_changed_or_untyped_plan_cannot_reach_docker(self):
        from search.operations.catalog import runtime as catalog_runtime

        original = self.stage_index_plan()
        changes = (
            {"schema_version": True},
            {"document_count": True},
            {"revision": "b" * 40},
            {"manifest_sha256": "c" * 64},
            {"bundle_path": "/other/private/bundle"},
        )
        for change in changes:
            with locked_state(self.config) as store:
                store.write(
                    "index-candidate.json",
                    {**original, **change},
                    replace=True,
                )
            with (
                self.subTest(change=change),
                patch.object(catalog_runtime, "start") as start,
                self.assertRaisesRegex(ValueError, "prepare_required"),
            ):
                lifecycle.start_index(self.config)
            start.assert_not_called()

    def test_new_metadata_invalidates_the_old_prepared_plan(self):
        from search.operations.catalog import runtime as catalog_runtime

        self.stage_index_plan()
        self.rows[0]["title"] = "Changed public metadata"
        self.sync()
        with (
            patch.object(catalog_runtime, "start") as start,
            self.assertRaisesRegex(ValueError, "prepare_required"),
        ):
            lifecycle.start_index(self.config)
        start.assert_not_called()

    def test_failed_index_operation_never_stores_secret_error_text(self):
        from search.operations.catalog import runtime as catalog_runtime

        self.stage_index_plan()
        with (
            patch.object(
                catalog_runtime, "start", side_effect=ValueError("private-key")
            ),
            self.assertRaises(ValueError),
        ):
            lifecycle.start_index(self.config)
        records = [
            path.read_text()
            for path in self.config.state_root.glob("op-*.json")
        ]
        self.assertTrue(
            any(json.loads(raw)["status"] == "failed" for raw in records)
        )
        self.assertTrue(all("private-key" not in raw for raw in records))

    def test_cli_dispatches_only_explicit_candidate_steps(self):
        for command in (
            "prepare-index",
            "start-index",
        ):
            with (
                self.subTest(command=command),
                patch(
                    "search.operations.config.load_config",
                    return_value=self.config,
                ),
                patch.object(
                    lifecycle,
                    command.replace("-", "_"),
                    return_value={
                        "status": "completed",
                        "active_changed": False,
                    },
                ) as action,
                patch("builtins.print"),
            ):
                self.assertEqual(
                    0, cli.main(["--config", "/unused/product.json", command])
                )
            action.assert_called_once_with(self.config)

    def test_cli_prepare_forwards_only_explicit_catalog_origin(self):
        for command in ("prepare-index",):
            with (
                self.subTest(command=command),
                patch(
                    "search.operations.config.load_config",
                    return_value=self.config,
                ),
                patch.object(
                    lifecycle,
                    command.replace("-", "_"),
                    return_value={"status": "vectors-complete"},
                ) as action,
                patch("builtins.print"),
            ):
                self.assertEqual(
                    0,
                    cli.main(
                        [
                            "--config",
                            "/unused/config.json",
                            command,
                            "--catalog-revision",
                            REVISION,
                        ]
                    ),
                )
            action.assert_called_once()
            self.assertEqual((self.config,), action.call_args.args)
            self.assertEqual(
                REVISION, action.call_args.kwargs["catalog_revision"]
            )

    def test_cli_stage_catalog_dispatches_the_existing_service_budget(self):
        from search.operations.catalog import existing_service

        for status, exit_code in (
            ("checkpoint", 2),
            ("vectors-complete", 0),
            ("blocked", 1),
        ):
            with (
                self.subTest(status=status),
                patch.object(
                    existing_service,
                    "stage",
                    return_value={"status": status, "staging_only": True},
                ) as stage,
                patch("builtins.print"),
            ):
                self.assertEqual(
                    exit_code,
                    cli.main(
                        [
                            "stage-catalog",
                            "--existing-service",
                            "/private/existing.json",
                            "--wall-seconds",
                            "4800",
                        ]
                    ),
                )
            stage.assert_called_once_with(
                None,
                repo_root=cli.ROOT,
                existing_service=Path("/private/existing.json"),
                wall_seconds=4800,
            )

"""Private query preparation with real projection/access and fake
Docker/OpenSearch."""

from __future__ import annotations

import base64
from contextlib import contextmanager, nullcontext, redirect_stderr
import copy
from dataclasses import fields, is_dataclass, replace
import errno
import hashlib
import io
from ipaddress import IPv4Network
import json
import os
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from search.operations.catalog import (
    access,
    connection,
    execution,
    policy,
    projection,
    query,
    reuse,
    transport,
)
from search.operations import cli, lifecycle
from search.operations.config import (
    GPUConfig,
    NativePublicEntry,
    ProductConfig,
)
from search.operations import state as product_state
from search.operations.deployment import cutover, query_verification
from search.operations.deployment.public_entry.profile import PublicEntryConfig
from search.operations.heartbeat import settings as heartbeat_settings
from search.operations.shared import persistent_usage, private_io
from tests.unit.catalog.test_access import AccessClient
from tests.unit.catalog.test_projection import (
    INDEX,
    ProjectionClient,
    make_bundle,
)
from tests.unit.catalog.test_vectors import host_context
from tests.unit.catalog.test_transport import Response
from tests.unit.catalog.test_reuse import PROFILE

READ_MATERIALS = connection.materials
EXPORT_CACHE = reuse.export
DEPLOYMENT_ID = "1" * 32


def changed_leaves(record):
    """Produce independent alterations to each leaf of a parsed fixture."""
    if is_dataclass(record):
        for field in fields(record):
            for path, value in changed_leaves(getattr(record, field.name)):
                yield (
                    (field.name, *path),
                    replace(record, **{field.name: value}),
                )
    elif isinstance(record, dict) and record:
        for key, nested in record.items():
            for path, value in changed_leaves(nested):
                yield (key, *path), {**record, key: value}
    elif isinstance(record, tuple) and record:
        for index, nested in enumerate(record):
            for path, value in changed_leaves(nested):
                yield (
                    (index, *path),
                    record[:index] + (value,) + record[index + 1 :],
                )
    else:
        yield (), "changed"


class QueryClient:
    def __init__(self, bundle):
        self.projection = ProjectionClient(bundle)
        self.access = AccessClient(len(bundle.documents))
        self.after_access = None
        self.before_write = None

    def request(self, method, path, payload=None, **kwargs):
        if (
            kwargs
            and not kwargs.get("ndjson")
            or path.startswith(access.SECURITY_PATH)
        ):
            if self.before_write and method == "PUT" and not kwargs:
                self.before_write()
            result = self.access.request(method, path, payload, **kwargs)
            if (
                self.after_access
                and method == "PUT"
                and path == "/" + INDEX + "/_mapping"
            ):
                hook, self.after_access = self.after_access, None
                hook(result)
            return result
        return self.projection.request(method, path, payload, **kwargs)


class CatalogQueryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bundle_temp = tempfile.TemporaryDirectory(
            prefix="depositar-query-bundle-"
        )
        cls.bundle = make_bundle(Path(cls.bundle_temp.name), count=2)

    @classmethod
    def tearDownClass(cls):
        cls.bundle_temp.cleanup()

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="depositar-query-host-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.context = host_context(
            self.root, self.bundle, self.bundle.manifest_sha256, 2
        )
        self.context.update(repo=self.root, runner=None)
        self.client = QueryClient(self.bundle)
        self.scan = projection.verify_vectors(self.client, self.bundle)
        self.runtime = {
            **execution.catalog_identity(self.context),
            "container_ids": {
                name: digit * 64
                for name, digit in (
                    ("fess-search", "1"),
                    ("opensearch-search", "2"),
                    ("ollama-embedding", "3"),
                )
            },
            "network_id": "4" * 64,
        }
        self.gate = {
            **execution.catalog_identity(self.context),
            "status": "vectors-complete",
            "runtime_sha256": execution.digest_record(self.runtime),
            "recipe_sha256": "5" * 64,
            "after_state_sha256": self.scan["after_state_sha256"],
        }
        name = self.context["plan"]["project"] + "_search_backend"
        self.proof = {
            key: self.runtime[key] for key in ("container_ids", "network_id")
        }
        self.containers, peers = [], {}
        for role, literal in (
            ("fess-search", "172.19.0.2"),
            ("opensearch-search", "172.19.0.3"),
        ):
            cid = self.runtime["container_ids"][role]
            self.containers.append(
                {
                    "Id": cid,
                    "NetworkSettings": {
                        "Networks": {
                            name: {
                                "IPAddress": literal,
                                "NetworkID": self.runtime["network_id"],
                            }
                        }
                    },
                }
            )
            peers[cid] = {"IPv4Address": literal + "/16"}
        self.network = {"Containers": peers}
        self.addCleanup(patch.stopall)
        self.runtime_mock = patch.object(
            execution, "require_runtime", return_value=(self.runtime, {})
        ).start()
        patch.object(
            execution, "inspect_runtime", side_effect=self.snapshot
        ).start()
        self.gate_mock = patch.object(
            query.vectors, "verify_complete", return_value=self.gate
        ).start()
        self.source_mock = patch.object(
            query,
            "require_clean_revision",
            return_value=self.context["plan"]["revision"],
        ).start()
        self.materials_mock = patch.object(
            connection, "materials", return_value=("a" * 64, b"sealed-ca")
        ).start()
        self.cache_mock = patch.object(
            reuse,
            "export",
            return_value={"status": "exported", "cached_count": 2},
        ).start()
        self.factory_calls = []

    def snapshot(self, context, images, *, include_snapshot):
        self.assertIs(include_snapshot, True)
        return self.proof, self.containers, self.network

    def os_factory(self, peer, ca, admin):
        self.factory_calls.append(("index", peer, ca, admin))
        return self.client

    def runs(self):
        root = self.root / "query-operations"
        return sorted(
            (path for path in root.iterdir() if path.is_dir()),
            key=lambda p: p.stat().st_mtime_ns,
        )

    def archived(self, run):
        return self.root / "query-abandoned" / run.name

    def provision(self):
        return query._provision(self.context, self.os_factory)

    def replace_record(self, path, value):
        fd = private_io.open_directory(path.parent)
        try:
            private_io.write_json(
                fd, path.name, value, replace=True, max_bytes=32 * 1024
            )
        finally:
            os.close(fd)

    def test_real_projection_access_and_durable_intent_without_website(self):
        intents = []

        def require_intent():
            runs = self.runs()
            self.assertEqual(1, len(runs))
            self.assertEqual(
                {"started.json"}, {p.name for p in runs[0].iterdir()}
            )
            started = json.loads((runs[0] / "started.json").read_text())
            self.assertEqual(runs[0].name, started["run_id"])
            intents.append(started)

        self.client.before_write = require_intent
        report = self.provision()
        self.assertEqual("query-ready", report["status"])
        self.assertIs(report["active_changed"], False)
        self.assertIs(report["website_started"], False)
        self.assertIs(report["runtime_verified"], True)
        self.assertEqual(INDEX, report["index"])
        self.assertEqual(2, report["document_count"])
        self.assertEqual(
            [("index", "172.19.0.3", b"sealed-ca", "a" * 64)] * 2,
            self.factory_calls,
        )
        root = self.root / "query-access"
        self.assertEqual(query.QUERY_FILES, {p.name for p in root.iterdir()})
        for path in (*root.iterdir(), *self.runs()[0].iterdir()):
            self.assertEqual(0o600, path.stat().st_mode & 0o777)
        encoded = (
            json.dumps(report) + (self.runs()[0] / "complete.json").read_text()
        )
        self.assertNotIn(self.client.access.password, encoded)
        self.assertNotIn("a" * 64, encoded)
        self.assertNotIn("b" * 64, encoded)
        completed = json.loads((self.runs()[0] / "complete.json").read_text())
        self.assertEqual(6, len(completed["reports"]["access"]["probes"]))
        self.assertEqual(3, len(self.client.access.admin_writes()))
        self.assertEqual(3, len(intents))

    def test_completed_repeat_rechecks_without_rotation_or_index_writes(
        self,
    ):
        self.provision()
        root = self.root / "query-access"
        before = {
            name: ((root / name).stat().st_ino, (root / name).read_bytes())
            for name in query.QUERY_FILES - {"ready.json"}
        }
        self.client.projection.calls.clear()
        self.client.access.calls.clear()
        report = self.provision()
        self.assertEqual("query-ready", report["status"])
        self.assertEqual(2, len(self.runs()))
        self.assertEqual([], self.client.access.admin_writes())
        self.assertTrue(
            all(
                method == "GET" or path.endswith("/_search")
                for method, path, _, _ in self.client.projection.calls
            )
        )
        for name, state in before.items():
            self.assertEqual(
                state,
                ((root / name).stat().st_ino, (root / name).read_bytes()),
            )

    def test_cache_export_follows_query_completion_and_receives_verified_scan(
        self,
    ):
        def export(context, client, scan, ready):
            self.assertIs(context, self.context)
            self.assertIs(client, self.client)
            self.assertEqual(self.scan, scan)
            saved = execution.read_record(
                self.root / "query-access", "ready.json"
            )
            self.assertEqual(saved, ready)
            completed = execution.read_record(
                self.root / "query-operations" / ready["run_id"],
                "complete.json",
            )
            self.assertEqual(
                ready["complete_sha256"], execution.digest_record(completed)
            )
            return {"status": "exported", "cached_count": 2}

        self.cache_mock.side_effect = export
        report = self.provision()
        self.assertEqual(
            {"status": "exported", "cached_count": 2}, report["vector_cache"]
        )
        self.cache_mock.assert_called_once()

    def test_failed_export_can_retry_from_completed_query_evidence(
        self,
    ):
        self.cache_mock.side_effect = ValueError("cache write interrupted")
        with self.assertRaisesRegex(ValueError, "cache write interrupted"):
            self.provision()
        first = execution.read_record(self.root / "query-access", "ready.json")
        self.assertTrue(
            (
                self.root
                / "query-operations"
                / first["run_id"]
                / "complete.json"
            ).exists()
        )
        self.client.access.calls.clear()
        self.cache_mock.side_effect = None
        report = self.provision()
        self.assertEqual("query-ready", report["status"])
        self.assertEqual([], self.client.access.admin_writes())
        self.assertEqual(2, self.cache_mock.call_count)

    def interrupt_before_ready(self):
        original_write = query._write

        def write(root, name, value, **kwargs):
            if name == "complete.json":
                raise KeyboardInterrupt
            original_write(root, name, value, **kwargs)

        with (
            patch.object(query, "_write", side_effect=write),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.provision()
        root = self.root / "query-access"
        self.assertEqual(
            {access.SECRET_NAME, access.BINDING_NAME},
            {path.name for path in root.iterdir()},
        )
        (run,) = self.runs()
        self.assertEqual(
            {"started.json"}, {path.name for path in run.iterdir()}
        )
        return run, self.client.access.password

    def test_recovery_revokes_bound_access_and_seals_new_authority(self):
        run, old_password = self.interrupt_before_ready()
        original_intent = (run / "started.json").read_bytes()
        self.client.access.calls.clear()
        ready = self.provision()
        self.assertEqual("query-ready", ready["status"])
        self.assertNotEqual(old_password, self.client.access.password)
        self.assertFalse(run.exists())
        run = self.archived(run)
        self.assertEqual(original_intent, (run / "started.json").read_bytes())
        self.assertEqual(
            "abandoned", execution.read_record(run, "abandoned.json")["status"]
        )
        raw_client = self.client.access
        self.assertEqual(
            ["DELETE"] * 3 + ["PUT"] * 3,
            [method for method, *_ in raw_client.admin_writes()],
        )
        self.assertEqual(
            (401, None),
            raw_client.request(
                "POST",
                "/" + INDEX + "/_search",
                {"size": 0},
                username=access.USER,
                password=old_password,
            ),
        )
        self.assertEqual(1, len(self.runs()))
        with patch.object(
            query.vectors,
            "read_complete_evidence",
            return_value=(self.gate, self.runtime, {}),
        ):
            authority = query.read_authority(self.context)
        self.assertEqual(
            ready["query_receipt_sha256"], authority["query_receipt_sha256"]
        )

    def test_recovery_refuses_a_changed_catalog_identity(self):
        run, password = self.interrupt_before_ready()
        self.gate["recipe_sha256"] = "8" * 64
        self.client.access.calls.clear()
        with self.assertRaisesRegex(query.RuntimeError, "identity_changed"):
            self.provision()
        self.assertFalse((run / "abandoned.json").exists())
        self.assertEqual([], self.client.access.admin_writes())
        self.assertEqual(password, self.client.access.password)

    def test_recovery_preserves_multiple_matching_incomplete_runs(self):
        first, old_password = self.interrupt_before_ready()
        started = execution.read_record(first, "started.json")
        second = first.parent / ("f" * 32)
        second.mkdir(mode=0o700)
        self.replace_record(
            second / "started.json", {**started, "run_id": second.name}
        )
        self.client.access.calls.clear()
        self.assertEqual("query-ready", self.provision()["status"])
        for run in (first, second):
            self.assertFalse(run.exists())
            self.assertEqual(
                "abandoned",
                execution.read_record(self.archived(run), "abandoned.json")[
                    "status"
                ],
            )
        self.assertEqual(1, len(self.runs()))
        self.assertNotEqual(old_password, self.client.access.password)
        self.assertEqual(
            ["DELETE"] * 3 + ["PUT"] * 3,
            [method for method, *_ in self.client.access.admin_writes()],
        )

    def interrupt_abandonment(self, *, publish):
        original_write = query._write
        written = []

        def write(root, name, value, **kwargs):
            if name != "abandoned.json":
                return original_write(root, name, value, **kwargs)
            written.append(root)
            if publish:
                original_write(root, name, value, **kwargs)
            else:
                # Simulate a process killed while writing the private record.
                temporary = root / (".record-" + "a" * 32)
                temporary.touch(mode=0o600)
                temporary.write_bytes(private_io.canonical(value)[:16])
            raise KeyboardInterrupt

        with (
            patch.object(query, "_write", side_effect=write),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.provision()
        (interrupted,) = written
        return interrupted

    def test_recovery_retries_an_interrupted_abandonment_record_write(self):
        run, _ = self.interrupt_before_ready()
        intent = (run / "started.json").read_bytes()
        interrupted = self.interrupt_abandonment(publish=False)
        self.assertEqual(1, len(list(interrupted.glob(".record-*"))))
        self.assertEqual("query-ready", self.provision()["status"])
        archived = self.archived(run)
        self.assertEqual(intent, (archived / "started.json").read_bytes())
        self.assertEqual(
            {"started.json", "abandoned.json"},
            {path.name for path in archived.iterdir()},
        )
        self.assertFalse(run.exists())

    def test_recovery_retries_after_publishing_an_abandonment_record(self):
        run, _ = self.interrupt_before_ready()
        interrupted = self.interrupt_abandonment(publish=True)
        receipt = (interrupted / "abandoned.json").stat()
        self.client.access.calls.clear()
        self.assertEqual("query-ready", self.provision()["status"])
        self.assertEqual(
            receipt.st_ino,
            (self.archived(run) / "abandoned.json").stat().st_ino,
        )
        self.assertFalse(run.exists())
        self.assertEqual(
            ["PUT"] * 3,
            [method for method, *_ in self.client.access.admin_writes()],
        )

    def test_recovery_refuses_an_unrelated_file_in_a_pending_run(self):
        run, password = self.interrupt_before_ready()
        unknown = run / (".record-" + "a" * 32)
        unknown.touch(mode=0o600)
        self.client.access.calls.clear()
        with self.assertRaisesRegex(query.RuntimeError, "recovery_required"):
            self.provision()
        self.assertTrue(unknown.is_file())
        self.assertEqual(password, self.client.access.password)
        self.assertEqual([], self.client.access.admin_writes())

    def test_recovery_refuses_unrelated_temporary_contents_in_archive(self):
        self.interrupt_before_ready()
        interrupted = self.interrupt_abandonment(publish=False)
        (temporary,) = interrupted.glob(".record-*")
        temporary.write_bytes(b"unrelated private data")
        self.client.access.calls.clear()
        with self.assertRaisesRegex(query.RuntimeError, "recovery_required"):
            self.provision()
        self.assertEqual(b"unrelated private data", temporary.read_bytes())
        self.assertFalse((interrupted / "abandoned.json").exists())
        self.assertEqual([], self.client.access.admin_writes())

    def test_recovery_refuses_an_attached_release(self):
        run, password = self.interrupt_before_ready()
        self.network.update(
            Name=self.context["plan"]["project"] + "_search_backend",
            Internal=True,
            Attachable=False,
            Id=self.runtime["network_id"],
            Labels={
                "com.docker.compose.project": self.context["plan"]["project"]
            },
        )
        self.network["Containers"]["8" * 64] = {"IPv4Address": "172.19.0.8/16"}
        self.client.access.calls.clear()

        def observed(context, images, *, include_snapshot):
            policy.validate_runtime(
                context["plan"],
                context["compose"],
                images,
                self.containers,
                self.network,
            )
            return self.snapshot(
                context, images, include_snapshot=include_snapshot
            )

        with (
            patch.object(
                policy,
                "validate_core_containers",
                return_value=self.runtime["container_ids"],
            ),
            patch.object(execution, "inspect_runtime", side_effect=observed),
            self.assertRaisesRegex(
                query.RuntimeError, "network_peers_changed"
            ),
        ):
            self.provision()
        self.assertFalse((run / "abandoned.json").exists())
        self.assertEqual([], self.client.access.calls)
        self.assertEqual(password, self.client.access.password)

    def test_recovery_can_retry_after_losing_the_user_deletion_reply(self):
        run, password = self.interrupt_before_ready()

        def lose_reply(kind):
            if kind == "internalusers":
                raise ConnectionResetError("synthetic dropped reply")

        self.client.access.after_delete = lose_reply
        with self.assertRaisesRegex(access.AccessError, "transport_failed"):
            self.provision()
        self.assertFalse((run / "abandoned.json").exists())
        self.assertEqual({"roles"}, set(self.client.access.values))
        self.assertEqual(
            password,
            (self.root / "query-access" / access.SECRET_NAME)
            .read_text()
            .strip(),
        )
        self.client.access.after_delete = None
        self.assertEqual("query-ready", self.provision()["status"])
        self.assertTrue((self.archived(run) / "abandoned.json").exists())

    def test_recovery_refuses_a_remote_user_with_a_different_password(self):
        run, _ = self.interrupt_before_ready()
        self.client.access.password = "f" * 64
        self.client.access.calls.clear()
        with self.assertRaisesRegex(query.RuntimeError, "recovery_required"):
            self.provision()
        self.assertFalse((run / "abandoned.json").exists())
        self.assertEqual([], self.client.access.admin_writes())

    def test_recovery_revokes_partial_grant_before_creating_a_new_identity(
        self,
    ):
        self.client.access.fail_put = "rolesmapping"
        with self.assertRaisesRegex(access.AccessError, "provision_failed"):
            self.provision()
        old_password = self.client.access.password
        self.assertEqual(
            {"roles", "internalusers"}, set(self.client.access.values)
        )
        self.assertFalse(
            (self.root / "query-access" / access.BINDING_NAME).exists()
        )
        self.client.access.fail_put = None
        self.assertEqual("query-ready", self.provision()["status"])
        self.assertNotEqual(old_password, self.client.access.password)
        self.assertEqual(
            ["PUT"] * 3 + ["DELETE"] * 2 + ["PUT"] * 3,
            [method for method, *_ in self.client.access.admin_writes()],
        )

    def test_recovery_preserves_unpublished_completion_record(
        self,
    ):
        original_write = query._write

        def write(root, name, value, **kwargs):
            if name == "ready.json":
                raise KeyboardInterrupt
            return original_write(root, name, value, **kwargs)

        with (
            patch.object(query, "_write", side_effect=write),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.provision()
        (run,) = self.runs()
        original_complete = execution.read_record(run, "complete.json")
        original_bytes = (run / "complete.json").read_bytes()
        self.assertEqual("query-ready", self.provision()["status"])
        self.assertFalse(run.exists())
        run = self.archived(run)
        self.assertEqual(original_bytes, (run / "complete.json").read_bytes())
        self.assertEqual(
            original_complete, execution.read_record(run, "complete.json")
        )
        self.assertEqual(
            execution.digest_record(original_complete),
            execution.read_record(run, "abandoned.json")["complete_sha256"],
        )

    def test_recovery_of_read_only_repeat_keeps_the_sealed_credential(self):
        original = self.provision()
        password = self.client.access.password
        self.client.access.calls.clear()
        with (
            patch.object(
                query, "_verify_final_state", side_effect=KeyboardInterrupt
            ),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.provision()
        pending = next(
            path for path in self.runs() if path.name != original["run_id"]
        )
        self.assertEqual("query-ready", self.provision()["status"])
        self.assertEqual(password, self.client.access.password)
        self.assertEqual([], self.client.access.admin_writes())
        self.assertFalse(pending.exists())
        self.assertTrue((self.archived(pending) / "abandoned.json").is_file())

    def test_mapping_timeout_receipt(self):
        self.assert_projection_failure_receipt(
            "PUT",
            "_mapping",
            TimeoutError("private upstream"),
            "mapping",
            "timeout",
        )

    def test_bulk_connection_refused_receipt(self):
        self.assert_projection_failure_receipt(
            "POST",
            "_bulk",
            ConnectionRefusedError("private upstream"),
            "update",
            "refused",
        )

    def test_refresh_connection_reset_receipt(self):
        self.assert_projection_failure_receipt(
            "POST",
            "_refresh",
            ConnectionResetError("private upstream"),
            "refresh",
            "reset",
        )

    def test_inventory_response_too_large_receipt(self):
        error = transport.TransportError("private upstream")
        error.transport = "too_large"
        self.assert_projection_failure_receipt(
            "POST",
            "_search",
            error,
            "verify",
            "too_large",
        )

    def test_unclassified_transport_failure_receipt(self):
        self.assert_projection_failure_receipt(
            "GET",
            "_mapping",
            ValueError("private upstream"),
            "mapping",
            "other",
        )

    def test_cli_omits_unrecognized_projection_diagnostics(self):
        error = projection.ProjectionError(
            "catalog_projection_transport_failed"
        )
        for phase, transport_kind in (
            ("private upstream", "timeout"),
            ("mapping", "private upstream"),
            ("mapping", ["timeout"]),
        ):
            with self.subTest(phase=phase, transport=transport_kind):
                error.phase, error.transport = phase, transport_kind
                report = cli._failure_report(error, "prepare-query")
                self.assertEqual(
                    "catalog_projection_transport_failed", report["error_code"]
                )
                self.assertNotIn("phase", report)
                self.assertNotIn("transport", report)

    def assert_projection_failure_receipt(
        self, method, endpoint, failure, phase, kind
    ):
        downstream = self.client.request

        def request(action, path, payload=None, **kwargs):
            if action == method and path.endswith("/" + endpoint):
                raise failure
            return downstream(action, path, payload, **kwargs)

        stderr = io.StringIO()
        with (
            patch("search.operations.config.load_config"),
            patch.object(self.client, "request", side_effect=request),
            patch.object(
                lifecycle,
                "prepare_query",
                side_effect=lambda _: self.provision(),
            ),
            redirect_stderr(stderr),
        ):
            self.assertEqual(
                1, cli.main(["--config", "fixture.json", "prepare-query"])
            )
        report = json.loads(stderr.getvalue())
        self.assertEqual(
            "catalog_projection_transport_failed", report["error_code"]
        )
        self.assertEqual(phase, report["phase"])
        self.assertEqual(kind, report["transport"])
        self.assertNotIn("private upstream", stderr.getvalue())

    def test_checkpoint_gate_blocks_before_credentials_or_query_files(self):
        self.gate_mock.side_effect = query.RuntimeError(
            "catalog_vector_completion_evidence_missing"
        )
        with self.assertRaisesRegex(
            query.RuntimeError, "completion_evidence_missing"
        ):
            self.provision()
        self.materials_mock.assert_not_called()
        self.assertEqual([], list(self.root.iterdir()))

    def test_partition_digest_mismatch_blocks_before_any_query_mutation(self):
        self.gate["after_state_sha256"] = "0" * 64
        with self.assertRaisesRegex(
            query.RuntimeError, "vector_evidence_changed"
        ):
            self.provision()
        self.assertEqual([], list(self.root.iterdir()))
        self.assertEqual([], self.client.access.admin_writes())

    def test_invalid_network_or_peer_blocks_before_credentials(
        self,
    ):
        for field, value in (
            ("IPAddress", "8.8.8.8"),
            ("NetworkID", "8" * 64),
            ("IPAddress", "172.19.0.9"),
        ):
            with self.subTest(field=field):
                snapshot = copy.deepcopy(self.containers)
                attachment = next(
                    iter(
                        self.containers[0]["NetworkSettings"][
                            "Networks"
                        ].values()
                    )
                )
                attachment[field] = value
                with self.assertRaisesRegex(
                    query.RuntimeError, "peer_changed"
                ):
                    self.provision()
                self.materials_mock.assert_not_called()
                self.containers = snapshot
        self.assertEqual([], list(self.root.iterdir()))

    def test_changed_runtime_proof_blocks_before_credentials(self):
        self.proof = {**self.proof, "network_id": "0" * 64}
        with self.assertRaisesRegex(query.RuntimeError, "runtime_changed"):
            self.provision()
        self.materials_mock.assert_not_called()

    def test_invalid_query_access_report_never_publishes_ready(self):
        original = access.provision_access

        def invalid(*args):
            return {**original(*args), "created": 1}

        with patch.object(access, "provision_access", side_effect=invalid):
            with self.assertRaisesRegex(query.RuntimeError, "report_invalid"):
                self.provision()
        self.assertFalse((self.root / "query-access/ready.json").exists())

    def test_changed_vector_bytes_after_accounts_fail_closed(self):
        from search.planning import index_filters

        self.client.after_access = lambda _: self.client.projection.rows[0][
            "_source"
        ][index_filters.VECTOR_PATH][0]["vector"].__setitem__(0, 2.0)
        with self.assertRaisesRegex(
            query.RuntimeError, "permissions_or_projection_changed"
        ):
            self.provision()
        self.assertFalse((self.root / "query-access/ready.json").exists())

    def test_secret_replacement_after_probes_prevents_completion(
        self,
    ):
        def replace_secret(_):
            fd = private_io.open_directory(self.root / "query-access")
            try:
                private_io.write_file(
                    fd,
                    access.SECRET_NAME,
                    b"9" * 64 + b"\n",
                    replace=True,
                    max_bytes=65,
                )
            finally:
                os.close(fd)

        self.client.after_access = replace_secret
        with self.assertRaisesRegex(access.AccessError, "secret_changed"):
            self.provision()
        self.assertFalse((self.runs()[0] / "complete.json").exists())

    def test_started_receipt_replacement_after_query_probes_fails_closed(self):
        def replace_started(_):
            path = self.runs()[-1] / "started.json"
            value = json.loads(path.read_text())
            value["run_id"] = "9" * 32
            self.replace_record(path, value)

        self.client.after_access = replace_started
        with self.assertRaisesRegex(query.RuntimeError, "receipt_changed"):
            self.provision()
        self.assertFalse((self.root / "query-access/ready.json").exists())

    def test_same_shape_ready_receipt_tampering_is_not_authority(self):
        self.provision()
        path = self.root / "query-access/ready.json"
        value = json.loads(path.read_text())
        value["complete_sha256"] = "0" * 64
        self.replace_record(path, value)
        with self.assertRaisesRegex(query.RuntimeError, "receipt_changed"):
            self.provision()
        self.assertEqual(1, len(self.runs()))

    def test_history_report_integer_instead_of_bool_is_rejected(self):
        self.provision()
        path = self.runs()[0] / "complete.json"
        value = json.loads(path.read_text())
        value["reports"]["access"]["created"] = 1
        self.replace_record(path, value)
        with self.assertRaisesRegex(query.RuntimeError, "report_invalid"):
            self.provision()
        self.assertEqual(1, len(self.runs()))

    def test_symlink_or_extra_query_file_not_adopted(self):
        self.provision()
        (self.root / "query-access/unexpected").touch()
        with self.assertRaisesRegex(query.RuntimeError, "inventory_changed"):
            self.provision()
        self.assertEqual(1, len(self.runs()))

    def test_legacy_fess_query_secret_is_rejected_without_mutation(self):
        self.prepare_authority()
        legacy = self.root / "query-access/fess-query-password"
        legacy.write_text("7" * 64 + "\n")
        legacy.chmod(0o600)
        before = self.authority_snapshot()
        for action in (
            self.provision,
            lambda: query.read_authority(self.context),
        ):
            with (
                self.subTest(action=action),
                self.assertRaisesRegex(
                    query.RuntimeError, "inventory_changed"
                ),
            ):
                action()
            self.assertEqual(before, self.authority_snapshot())
        self.assertEqual([], self.client.access.admin_writes())

    def test_legacy_dual_actor_identity_is_not_automatically_adopted(self):
        self.prepare_authority()
        for path in (
            self.root / "query-operations/identity.json",
            self.root / "query-access/ready.json",
        ):
            record = json.loads(path.read_text())
            identity = record["identity"] if "identity" in record else record
            identity["kind"] = "private-catalog-query"
            self.replace_record(path, record)
        before = self.authority_snapshot()
        for action in (
            self.provision,
            lambda: query.read_authority(self.context),
        ):
            with (
                self.subTest(action=action),
                self.assertRaisesRegex(query.RuntimeError, "identity_changed"),
            ):
                action()
            self.assertEqual(before, self.authority_snapshot())
        self.assertEqual([], self.client.access.admin_writes())

    def test_legacy_fess_report_is_rejected_even_with_updated_receipt_digest(
        self,
    ):
        self.prepare_authority()
        complete_path = self.runs()[0] / "complete.json"
        complete = json.loads(complete_path.read_text())
        complete["reports"]["fess"] = {"created": True}
        self.replace_record(complete_path, complete)
        ready_path = self.root / "query-access/ready.json"
        ready = json.loads(ready_path.read_text())
        ready["complete_sha256"] = execution.digest_record(complete)
        self.replace_record(ready_path, ready)
        before = self.authority_snapshot()
        for action in (
            self.provision,
            lambda: query.read_authority(self.context),
        ):
            with (
                self.subTest(action=action),
                self.assertRaisesRegex(query.RuntimeError, "report_invalid"),
            ):
                action()
            self.assertEqual(before, self.authority_snapshot())
        self.assertEqual([], self.client.access.admin_writes())

    def test_existing_remote_query_user_missing_is_not_silently_recreated(
        self,
    ):
        self.provision()
        self.client.access.values.pop("internalusers")
        writes = list(self.client.access.admin_writes())
        with self.assertRaisesRegex(access.AccessError, "permissions_changed"):
            self.provision()
        self.assertEqual(writes, self.client.access.admin_writes())
        self.assertFalse((self.runs()[-1] / "complete.json").exists())

    def test_denial_probe_failure_never_claims_query_access_ready(self):
        self.client.access.probe_status[
            ("PUT", "/" + INDEX + "/_doc/authorization-probe")
        ] = 200
        with self.assertRaisesRegex(
            access.AccessError, "privilege_probe_failed"
        ):
            self.provision()
        self.assertFalse((self.root / "query-access/ready.json").exists())

    def test_projection_removed_during_query_probes_never_publishes_ready(
        self,
    ):
        from search.planning import index_filters

        def remove_projection(_):
            self.client.projection.mapping[INDEX]["mappings"][
                "properties"
            ].pop(index_filters.FIELD)
            for row in self.client.projection.rows:
                row["_source"].pop(index_filters.FIELD)

        self.client.after_access = remove_projection
        with self.assertRaisesRegex(
            projection.ProjectionError, "mapping_changed"
        ):
            self.provision()
        self.assertFalse((self.root / "query-access/ready.json").exists())
        self.assertFalse((self.runs()[0] / "complete.json").exists())

    def test_role_escalation_during_query_probes_never_publishes_ready(self):
        self.client.after_access = lambda _: self.client.access.values[
            "roles"
        ].__setitem__("cluster_permissions", ["cluster_all"])
        with self.assertRaisesRegex(access.AccessError, "permissions_changed"):
            self.provision()
        self.assertFalse((self.root / "query-access/ready.json").exists())
        self.assertFalse((self.runs()[0] / "complete.json").exists())

    def test_history_limit_rejects_new_run_but_accepts_final_completion(
        self,
    ):
        with patch.object(query, "MAX_RUNS", 1):
            self.assertEqual("query-ready", self.provision()["status"])
            with self.assertRaisesRegex(
                query.RuntimeError, "history_invalid_or_full"
            ):
                self.provision()
        self.assertEqual(1, len(self.runs()))

    def test_final_privilege_probe_cannot_replace_query_secret_before_ready(
        self,
    ):
        verify = access.verify_access

        def replace_after_probe(*args):
            report = verify(*args)
            fd = private_io.open_directory(self.root / "query-access")
            try:
                private_io.write_file(
                    fd,
                    access.SECRET_NAME,
                    b"9" * 64 + b"\n",
                    replace=True,
                    max_bytes=65,
                )
            finally:
                os.close(fd)
            return report

        with (
            patch.object(
                access, "verify_access", side_effect=replace_after_probe
            ),
            self.assertRaisesRegex(query.RuntimeError, "secret_changed"),
        ):
            self.provision()
        self.assertFalse((self.root / "query-access/ready.json").exists())
        self.assertFalse((self.runs()[0] / "complete.json").exists())

    def test_material_reader_uses_bounded_private_files_and_never_writes(self):
        secret_root, ca_root = (
            self.root / "secrets",
            self.root / "opensearch/config",
        )
        secret_root.mkdir(mode=0o700)
        ca_root.parent.mkdir(mode=0o700)
        ca_root.mkdir(mode=0o700)
        fd = private_io.open_directory(secret_root)
        try:
            for name, digit in (
                ("opensearch_admin_password", "6"),
                ("fess_initial_admin_password", "7"),
            ):
                private_io.write_file(
                    fd, name, (digit * 64 + "\n").encode("ascii"), max_bytes=65
                )
        finally:
            os.close(fd)
        (secret_root / "fess_initial_admin_password").chmod(0o644)
        fd = private_io.open_directory(ca_root)
        try:
            private_io.write_file(
                fd, "root-ca.pem", b"test-ca-bytes\n", max_bytes=64 * 1024
            )
            os.chmod("root-ca.pem", 0o400, dir_fd=fd, follow_symlinks=False)
        finally:
            os.close(fd)
        files = [*secret_root.iterdir(), *ca_root.iterdir()]
        before = {
            path: (path.stat().st_ino, path.read_bytes()) for path in files
        }
        self.assertEqual(
            ("6" * 64, b"test-ca-bytes\n"), READ_MATERIALS(self.context)
        )
        self.assertEqual(
            before,
            {path: (path.stat().st_ino, path.read_bytes()) for path in files},
        )
        (secret_root / "opensearch_admin_password").chmod(0o644)
        with self.assertRaisesRegex(ValueError, "file_unsafe"):
            READ_MATERIALS(self.context)

    def test_public_facade_loads_sealed_context_and_holds_catalog_lock(self):
        events = []

        @contextmanager
        def lock(context):
            self.assertIs(context, self.context)
            events.append("lock")
            yield
            events.append("unlock")

        with (
            patch.object(
                execution, "load_context", return_value=self.context
            ) as load,
            patch.object(execution, "operation_lock", side_effect=lock),
        ):
            report = query.provision(
                "config",
                "plan",
                repo_root=self.root,
                opensearch_factory=self.os_factory,
            )
        load.assert_called_once_with(
            "config", "plan", repo_root=self.root, runner=None
        )
        self.assertEqual(["lock", "unlock"], events)
        self.assertEqual("query-ready", report["status"])

    def prepare_authority(self):
        self.provision()
        patch.object(
            query.vectors,
            "read_complete_evidence",
            return_value=(self.gate, self.runtime, {}),
        ).start()
        self.client.projection.calls.clear()
        self.client.access.calls.clear()
        self.runtime_mock.reset_mock()

    def authority_snapshot(self):
        return {
            str(path.relative_to(self.root)): (
                path.stat().st_ino,
                path.read_bytes(),
            )
            for path in self.root.rglob("*")
            if path.is_file()
        }

    def verify_authority(self, observer=None):
        return query.verify_authority(
            self.context,
            observe_runtime=observer
            or (lambda _: (self.proof, self.containers, self.network)),
            opensearch_factory=self.os_factory,
        )

    def deployment_fixture(self):
        self.prepare_authority()
        for container in self.containers:
            container.update(self.inspect_row(container["Id"]))
        embedding = self.proof["container_ids"]["ollama-embedding"]
        self.containers.append(self.inspect_row(embedding))
        self.network["Containers"][embedding] = {
            "IPv4Address": "172.19.0.4/16"
        }
        self.context.update(
            config=ProductConfig(
                2,
                self.root,
                None,
                None,
                None,
                GPUConfig("GPU-a", ("GPU-b", "GPU-c"), "GPU-d"),
            ),
            source_revision=self.context["plan"]["revision"],
        )
        image = {"image_id": "sha256:" + "a" * 64}
        self.deployment_host = SimpleNamespace(
            peer=None,
            compose={"name": "release-fixture"},
            image_proof=image,
            inference_compose={"name": "inference-fixture"},
            query_inference={"receipt": {"runtime_verified": True}},
            query_inference_rows=[self.inspect_row("9" * 64)],
            query_manifest=query_verification.release_manifest(
                {"conversation-api": image},
                {"api": {"model": {"sha256": "b" * 64}}},
                {"scope-model": {"image_id": "sha256:" + "c" * 64}},
                {"project": "inference-fixture"},
                {"status": "sealed"},
            ),
            query_release_rows=[self.inspect_row("8" * 64)],
            observe=lambda _: (self.proof, self.containers, self.network),
        )
        original = self.client.request
        wire = object.__new__(transport.OpenSearchClient)
        wire._remaining = lambda: 20
        expired = threading.Event()
        takes = iter(range(10000))

        def http(method, path, payload=None, *, page=None, **kwargs):
            status, value = original(method, path, payload, **kwargs)
            if page is None:
                return status, value
            if method == "POST":
                value = {"took": next(takes), **value}
            response = SimpleNamespace(
                status=status,
                getheader=lambda *_: "application/json",
            )
            return wire._response_value(
                response,
                private_io.canonical(value)
                if method == "GET"
                else json.dumps(value, separators=(",", ":")).encode(),
                expired,
                page,
            )

        self.client.request = http
        call = query.verify_authority

        def verify(ctx, **options):
            return call(ctx, opensearch_factory=self.os_factory, **options)

        patch.object(query, "verify_authority", side_effect=verify).start()

    @staticmethod
    def inspect_row(identifier):
        return {
            "Id": identifier,
            "State": {"StartedAt": "fixture-start"},
            "Image": "sha256:" + "7" * 64,
            "Config": {},
            "HostConfig": {},
            "Mounts": [
                {"Source": "/fixture", "Destination": "/catalog", "RW": False}
            ],
        }

    @contextmanager
    def deployment_store(self):
        with (
            tempfile.TemporaryDirectory(dir=self.root) as raw,
            tempfile.TemporaryDirectory(dir="/dev/shm") as runtime,
            patch.dict(
                os.environ,
                {
                    "XDG_RUNTIME_DIR": runtime,
                    query_verification.OPERATION_ENV: DEPLOYMENT_ID,
                },
            ),
        ):
            root = Path(raw)
            (root / "candidate.json").write_text(
                '{"source_revision":"fixture"}'
            )
            (root / "candidate.json").chmod(0o600)
            yield root

    def proof_path(self, root):
        return query_verification.cache_directory(root) / (
            query_verification.CACHE_FILE
        )

    def deployment_step(
        self,
        root,
        name,
        *,
        start=False,
        checks=2,
        scope=None,
        reject=False,
    ):
        fd = private_io.open_directory(root)
        store = product_state.StateStore(root, fd)
        revision = self.context["plan"]["revision"]
        try:
            with (
                scope if scope is not None else nullcontext(),
                query_verification.step(store, name, revision) as outcome,
                query.phase_timer.recording() as timings,
            ):
                for index in range(checks):
                    if start and index == 0:
                        rows = self.deployment_host.query_release_rows
                        self.deployment_host.query_release_rows = []
                    query_verification.verify(
                        self.context, self.deployment_host
                    )
                    if start and index == 0:
                        self.deployment_host.query_release_rows = rows
                if name == "activate-gateway":
                    outcome["active_changed"] = True
                if reject:
                    raise RuntimeError("fixture rejects after authority check")
            receipt = store.read(outcome.receipt)
            self.assertNotIn("query_verification", receipt)
            self.assertIn(receipt, product_state.operation_receipts(store))
            evidence = outcome.query_verification
            self.assertFalse(list(root.glob("query-verification-*.json")))
            modes = [check["mode"] for check in evidence["checks"]]
        finally:
            os.close(fd)
        return modes, timings, evidence

    def test_deployment_reuses_only_after_release_runtime_is_present(self):
        self.deployment_fixture()
        with self.deployment_store() as root:
            start, timings, evidence = self.deployment_step(
                root, "start-release", start=True
            )
            self.assertEqual(["full", "full"], start)
            self.assertEqual(4, timings["query_projection"]["count"])
            path = self.proof_path(root)
            self.assertEqual(0o600, path.stat().st_mode & 0o777)
            origin = evidence["receipt"]
            prepare, timings, carried = self.deployment_step(
                root, "prepare-gateway"
            )
            self.assertEqual(["reused", "reused"], prepare)
            self.assertEqual(origin, carried["checks"][0]["origin_operation"])
            self.assertNotIn("query_projection", timings)
            self.assertEqual(4, timings["query_permissions"]["count"])
            activate, timings, evidence = self.deployment_step(
                root, "activate-gateway"
            )
            self.assertEqual(["reused", "reused"], activate)
            self.assertEqual(origin, evidence["checks"][0]["origin_operation"])
            self.assertNotIn("query_projection", timings)
            self.assertEqual(4, timings["query_projection_witness"]["count"])
            self.assertEqual(4, timings["query_permissions"]["count"])
            self.assertEqual([path], list(path.parent.iterdir()))

    def assert_deployment_full_check(self, name, change, *, reason=None):
        with self.subTest(change=name), self.deployment_store() as root:
            self.assertEqual(
                ["full", "reused"],
                self.deployment_step(root, "start-release")[0],
            )
            with change(root):
                modes, timings, evidence = self.deployment_step(
                    root, "prepare-gateway", checks=1
                )
            self.assertEqual(["full"], modes)
            self.assertEqual(2, timings["query_projection"]["count"])
            if reason:
                self.assertEqual(reason, evidence["checks"][0]["reason"])

    def test_failed_preparation_cache_cannot_spend_rollback_receipt_budget(
        self,
    ):
        self.deployment_fixture()
        with self.deployment_store() as root:
            self.deployment_step(root, "start-release")
            with self.assertRaisesRegex(RuntimeError, "fixture rejects"):
                self.deployment_step(root, "prepare-gateway", reject=True)
            self.assertTrue(self.proof_path(root).is_file())
            receipt_bytes = sum(
                item.stat().st_size for item in root.glob("op-*.json")
            )
            stop_bytes = len(
                private_io.canonical(
                    {
                        "schema_version": 1,
                        "operation": "stop-release",
                        "source_revision": self.context["source_revision"],
                        "status": "staged",
                        "active_changed": False,
                    }
                )
            )
            with (root / ".record-interrupted").open("wb") as pending:
                pending.truncate(
                    persistent_usage.RECEIPT_BYTES
                    - 2 * product_state.MAX_BYTES
                    - receipt_bytes
                    - stop_bytes
                    - 200
                )
            self.deployment_step(root, "stop-release", checks=0)
            self.assertEqual(
                ["full"],
                self.deployment_step(root, "start-release", checks=1)[0],
            )
            self.assertEqual(4, len(list(root.glob("op-*.json"))))

    def test_cache_preserves_physical_space_for_the_whole_rollback(self):
        self.deployment_fixture()
        with self.deployment_store() as root:
            self.deployment_step(root, "start-release")
            parent = self.proof_path(root).parent.parent.stat()
            statvfs = os.fstatvfs

            def capacity(fd):
                info = os.fstat(fd)
                if (info.st_dev, info.st_ino) != (
                    parent.st_dev,
                    parent.st_ino,
                ):
                    return statvfs(fd)
                return SimpleNamespace(
                    f_bsize=4096,
                    f_frsize=4096,
                    f_favail=32,
                    f_files=64,
                    f_bavail=(
                        cutover.MIN_STATE_BYTES + cutover.MIN_DOCKER_BYTES
                    )
                    // 4096,
                    f_flag=0,
                )

            with patch.object(os, "fstatvfs", side_effect=capacity):
                modes, _, prepare = self.deployment_step(
                    root, "prepare-gateway", checks=1
                )
            self.assertEqual(["reused"], modes)
            self.assertEqual("staged", prepare["status"])
            self.assertEqual("unavailable", prepare["proof_status"])
            self.assertFalse(self.proof_path(root).exists())
            modes, timings, _ = self.deployment_step(
                root, "activate-gateway", checks=1
            )
            self.assertEqual(["full"], modes)
            self.assertEqual(2, timings["query_projection"]["count"])

    def test_cache_io_failure_including_post_link_fsync_discards_record(self):
        self.deployment_fixture()
        for operation in ("link", "fsync"):
            with (
                self.subTest(operation=operation),
                self.deployment_store() as root,
            ):
                self.deployment_step(root, "start-release")
                path = self.proof_path(root)
                with self.fail_cache_io(operation, path):
                    _, _, prepared = self.deployment_step(
                        root, "prepare-gateway", checks=1
                    )
                self.assertEqual("staged", prepared["status"])
                self.assertEqual("unavailable", prepared["proof_status"])
                self.assertEqual([], list(path.parent.iterdir()))
                modes, timings, _ = self.deployment_step(
                    root, "activate-gateway", checks=1
                )
                self.assertEqual(["full"], modes)
                self.assertEqual(2, timings["query_projection"]["count"])

    def fail_cache_io(self, operation, path):
        original = getattr(os, operation)
        parent = path.parent.stat()

        def link(source, target, **kwargs):
            if target == path.name:
                raise OSError(errno.EIO, "fixture cache link")
            return original(source, target, **kwargs)

        def fsync(fd):
            info = os.fstat(fd)
            if (info.st_dev, info.st_ino) == (parent.st_dev, parent.st_ino):
                if path.exists():
                    raise OSError(errno.EIO, "fixture cache directory fsync")
            return original(fd)

        return patch.object(
            os, operation, link if operation == "link" else fsync
        )

    def test_deployment_binding_changes_force_full_check(self):
        self.deployment_fixture()
        mount = self.containers[0]["Mounts"][0]
        release_row = self.deployment_host.query_release_rows[0]
        plan = self.context["plan"]
        changes = (
            ("catalog slot", plan, {"slot": "different"}),
            (
                "catalog start",
                self.containers[0]["State"],
                {"StartedAt": "new"},
            ),
            (
                "catalog image",
                self.containers[0],
                {"Image": "sha256:" + "9" * 64},
            ),
            ("catalog mount source", mount, {"Source": "/other"}),
            ("catalog mount read-only flag", mount, {"RW": True}),
            ("release ID", release_row, {"Id": "9" * 64}),
            ("release start", release_row["State"], {"StartedAt": "new"}),
            (
                "release intent",
                self.deployment_host.compose,
                {"name": "other"},
            ),
            (
                "release image",
                self.deployment_host.image_proof,
                {"image_id": "different"},
            ),
        )
        for name, target, replacement in changes:
            self.assert_deployment_full_check(
                name,
                lambda _, target=target, replacement=replacement: patch.dict(
                    target, replacement
                ),
            )

    def public_entry_fixture(self):
        file = self.root / "entry.json"
        secret = self.root / "edge-secret"
        tls = self.root / "tls"
        entry = NativePublicEntry(
            file,
            "10.23.1.0/28",
            "https://public.example.test",
            secret,
            tls,
            ingress_subnet=IPv4Network("10.23.2.0/28"),
            state_root=self.root / "entry",
        )
        self.context["config"] = replace(
            self.context["config"], native_public_entry=entry
        )
        profile = PublicEntryConfig(
            1,
            entry.state_root,
            entry.origin,
            secret,
            self.root / "redis",
            native_gateway_subnet=entry.subnet,
            native_gateway_tls=tls,
            network_subnets={"website": "10.23.3.0/28"},
        )
        return patch.object(
            query_verification,
            "load_public_entry_config",
            return_value=profile,
        )

    def test_reviewed_release_inputs_independently_force_full_verification(
        self,
    ):
        self.deployment_fixture()
        with self.public_entry_fixture() as parsed:
            config = self.context["config"]
            manifest = self.deployment_host.query_manifest
            profile = parsed.return_value
            changes = (
                (
                    "cache TTL",
                    patch.dict(
                        self.context,
                        config=replace(
                            config,
                            cache_ttl_seconds=60,
                        ),
                    ),
                ),
                (
                    "inference model evidence",
                    patch.dict(
                        manifest["models"]["api"]["model"],
                        sha256="9" * 64,
                    ),
                ),
                (
                    "inference image",
                    patch.dict(
                        manifest["inference_images"]["scope-model"],
                        image_id="sha256:" + "9" * 64,
                    ),
                ),
                (
                    "reserved ingress subnet",
                    patch.dict(
                        self.context,
                        config=replace(
                            config,
                            native_public_entry=replace(
                                config.native_public_entry,
                                ingress_subnet=IPv4Network("10.23.4.0/28"),
                            ),
                        ),
                    ),
                ),
                (
                    "parsed public entry",
                    patch.dict(
                        profile.network_subnets,
                        website="10.23.5.0/28",
                    ),
                ),
            )
            for label, change in changes:
                self.assert_deployment_full_check(
                    label, lambda _: change, reason="binding_changed"
                )

    def test_every_effective_configuration_leaf_is_bound(self):
        self.deployment_fixture()
        with self.public_entry_fixture():
            heartbeat = heartbeat_settings.parse(
                {
                    "urls_file": str(self.root / "heartbeat-urls"),
                    "allowed_hosts": ["monitor.example.test"],
                },
                self.root,
            )
            original = replace(self.context["config"], heartbeat=heartbeat)
            with patch.dict(self.context, config=original):
                for path, modified in changed_leaves(original):
                    self.assert_deployment_full_check(
                        path,
                        lambda _: patch.dict(self.context, config=modified),
                        reason="binding_changed",
                    )

    def test_deployment_manifest_and_admin_material_change_force_full_check(
        self,
    ):
        self.deployment_fixture()
        original = query.read_authority

        def authority(context):
            current = original(context)
            return {
                **current,
                "catalog_identity": {
                    **current["catalog_identity"],
                    "manifest_sha256": "4" * 64,
                },
            }

        self.assert_deployment_full_check(
            "sealed manifest",
            lambda _: patch.object(
                query, "read_authority", side_effect=authority
            ),
        )
        for name, materials in (
            ("admin password", ("8" * 64, b"sealed-ca")),
            ("root CA", ("a" * 64, b"different-ca")),
        ):
            self.assert_deployment_full_check(
                name,
                lambda _, materials=materials: patch.object(
                    connection, "materials", return_value=materials
                ),
            )

    def test_deployment_catalog_id_and_network_change_force_full_check(self):
        self.deployment_fixture()
        original = query.read_authority

        @contextmanager
        def change(_root):
            role = "fess-search"
            previous, replacement = self.proof["container_ids"][role], "d" * 64
            entry = self.network["Containers"][previous]

            def authority(context):
                current = original(context)
                return {
                    **current,
                    "runtime": {
                        **current["runtime"],
                        "container_ids": self.proof["container_ids"],
                    },
                }

            with (
                patch.dict(self.proof["container_ids"], {role: replacement}),
                patch.dict(self.containers[0], {"Id": replacement}),
                patch.dict(self.network["Containers"], {replacement: entry}),
                patch.object(query, "read_authority", side_effect=authority),
            ):
                yield

        self.assert_deployment_full_check(
            "catalog container replacement", change
        )
        old_ip = self.containers[0]["NetworkSettings"]["Networks"]
        attachment = next(iter(old_ip.values()))
        entry = self.network["Containers"][self.containers[0]["Id"]]

        @contextmanager
        def peer(_root):
            with (
                patch.dict(attachment, {"IPAddress": "172.19.0.9"}),
                patch.dict(entry, {"IPv4Address": "172.19.0.9/16"}),
            ):
                yield

        self.assert_deployment_full_check("pinned peer", peer)

        @contextmanager
        def network(_root):
            replacement = "e" * 64

            def authority(context):
                current = original(context)
                return {
                    **current,
                    "runtime": {
                        **current["runtime"],
                        "network_id": replacement,
                    },
                }

            with (
                patch.dict(self.proof, {"network_id": replacement}),
                patch.dict(attachment, {"NetworkID": replacement}),
                patch.dict(
                    next(
                        iter(
                            self.containers[1]["NetworkSettings"][
                                "Networks"
                            ].values()
                        )
                    ),
                    {"NetworkID": replacement},
                ),
                patch.object(query, "read_authority", side_effect=authority),
            ):
                yield

        self.assert_deployment_full_check(
            "catalog network replacement", network
        )

    def test_deployment_missing_unsafe_or_tampered_proof_forces_full_check(
        self,
    ):
        self.deployment_fixture()

        @contextmanager
        def modify(root, change):
            proof_path = self.proof_path(root)
            if change == "missing":
                proof_path.unlink()
            elif change == "mode":
                proof_path.chmod(0o644)
            elif change == "invalid":
                proof_path.write_text("{")
            else:
                record = json.loads(proof_path.read_bytes())
                if change == "altered valid JSON":
                    record["record"]["verified_ns"] += 1
                else:
                    record["record"].pop("binding")
                    record["sha256"] = execution.digest_record(
                        record["record"]
                    )
                proof_path.write_bytes(private_io.canonical(record))
            yield

        for name in (
            "missing",
            "mode",
            "invalid",
            "altered valid JSON",
            "valid digest without binding",
        ):
            self.assert_deployment_full_check(
                name, lambda root, name=name: modify(root, name)
            )

    def test_deployment_proof_requires_its_private_receipt(self):
        self.deployment_fixture()

        @contextmanager
        def remove_receipt(root):
            entry = json.loads(self.proof_path(root).read_bytes())
            (root / entry["record"]["producer"]).unlink()
            yield

        self.assert_deployment_full_check(
            "missing operation receipt", remove_receipt
        )

    def test_deployment_proof_expires_at_the_limit_and_after_reboot(self):
        self.deployment_fixture()
        start = ("fixture-boot", 100)
        with patch.object(query_verification, "_clock", return_value=start):
            for current in (
                ("fixture-boot", 100 + query_verification.MAX_AGE_NS),
                ("different-boot", 100),
                ("fixture-boot", 99),
            ):
                self.assert_deployment_full_check(
                    current,
                    lambda _, current=current: patch.object(
                        query_verification, "_clock", return_value=current
                    ),
                )

    def test_deployment_expiry_during_final_fence_forces_full_check(self):
        self.deployment_fixture()
        clock = [100]
        fence = query._verify_authority_fence

        def late_fence(*args):
            fence(*args)
            clock[0] = 100 + query_verification.MAX_AGE_NS

        with (
            self.deployment_store() as root,
            patch.object(
                query_verification,
                "_clock",
                side_effect=lambda: ("boot", clock[0]),
            ),
        ):
            self.deployment_step(root, "start-release")
            with patch.object(
                query, "_verify_authority_fence", side_effect=late_fence
            ):
                modes, timings, details = self.deployment_step(
                    root, "prepare-gateway", checks=1
                )
        self.assertEqual(["full"], modes)
        self.assertEqual("proof_expired", details["checks"][0]["reason"])
        self.assertEqual(2, timings["query_projection_witness"]["count"])
        self.assertEqual(2, timings["query_projection"]["count"])

    def test_deployment_missing_inventory_page_forces_two_full_scans(self):
        with patch.object(projection, "PAGE_SIZE", 1):
            self.deployment_fixture()
            for scan in (0, 1):
                with self.subTest(scan=scan), self.deployment_store() as root:
                    self.deployment_step(root, "start-release", checks=1)
                    self.omit_inventory_page(root, scan)
                    modes, timings, details = self.deployment_step(
                        root, "prepare-gateway", checks=1
                    )
                    self.assertEqual(["full"], modes)
                    self.assertEqual(
                        "scan_changed", details["checks"][0]["reason"]
                    )
                    self.assertEqual(2, timings["query_projection"]["count"])

    def test_deployment_runtime_storage_revoked_during_final_fence(self):
        self.deployment_fixture()
        fence = query._verify_authority_fence

        def revoke_storage(*args):
            fence(*args)
            Path(os.environ["XDG_RUNTIME_DIR"]).chmod(0o755)

        with self.deployment_store() as root:
            self.deployment_step(root, "start-release")
            with patch.object(
                query, "_verify_authority_fence", side_effect=revoke_storage
            ):
                modes, timings, details = self.deployment_step(
                    root, "prepare-gateway"
                )
        self.assertEqual(["full", "full"], modes)
        self.assertEqual(4, timings["query_projection"]["count"])
        self.assertEqual(
            ["runtime_directory_unsafe"] * 2,
            [check["reason"] for check in details["checks"]],
        )

    def omit_inventory_page(self, root, scan):
        proof = self.proof_path(root)
        entry = json.loads(proof.read_bytes())
        record = entry["record"]
        self.assertEqual(
            [0, 1], [page[2]["from"] for page in record["pages"][scan][1:-1]]
        )
        del record["pages"][scan][2]
        entry["sha256"] = execution.digest_record(record)
        proof.write_bytes(private_io.canonical(entry))

    def test_deployment_id_required_for_all_reuse(self):
        self.deployment_fixture()
        for operation_id, reason in (
            (None, "operation_id_missing"),
            ("2" * 32, "operation_id_changed"),
        ):
            with self.subTest(reason=reason), self.deployment_store() as root:
                self.deployment_step(root, "start-release")
                modes, timings, details = self.deployment_step(
                    root,
                    "prepare-gateway",
                    checks=1,
                    scope=query_verification.deployment(operation_id),
                )
                self.assertEqual(["full"], modes)
                self.assertEqual(reason, details["checks"][0]["reason"])
                self.assertEqual(2, timings["query_projection"]["count"])
        with self.deployment_store() as root:
            modes, _, _ = self.deployment_step(
                root,
                "start-release",
                scope=query_verification.deployment(None),
            )
            self.assertEqual(["full", "full"], modes)
            self.assertFalse(self.proof_path(root).exists())

    def test_deployment_runtime_storage_must_be_local_and_private(self):
        self.deployment_fixture()

        @contextmanager
        def bad_mode():
            runtime = Path(os.environ["XDG_RUNTIME_DIR"])
            runtime.chmod(0o755)
            try:
                yield
            finally:
                runtime.chmod(0o700)

        @contextmanager
        def bad_owner():
            owner = Path(os.environ["XDG_RUNTIME_DIR"]).stat()
            fstat = os.fstat

            def other_uid(fd):
                info = fstat(fd)
                if (info.st_dev, info.st_ino) != (owner.st_dev, owner.st_ino):
                    return info
                fields = list(info)
                fields[4] = owner.st_uid + 1
                return os.stat_result(fields)

            with patch.object(os, "fstat", side_effect=other_uid):
                yield

        for change, reason in (
            (
                patch.dict(os.environ, {"XDG_RUNTIME_DIR": ""}),
                "runtime_directory_missing",
            ),
            (
                patch.object(
                    query_verification, "_filesystem_type", return_value=0x6969
                ),
                "runtime_filesystem_untrusted",
            ),
            (bad_mode(), "runtime_directory_unsafe"),
            (bad_owner(), "runtime_directory_unsafe"),
        ):
            with self.subTest(change=change), self.deployment_store() as root:
                self.deployment_step(root, "start-release")
                with change:
                    modes, timings, details = self.deployment_step(
                        root, "prepare-gateway"
                    )
                self.assertEqual(["full", "full"], modes)
                self.assertEqual(
                    [reason] * 2,
                    [check["reason"] for check in details["checks"]],
                )
                self.assertEqual(4, timings["query_projection"]["count"])

    def test_deployment_reports_failed_check_details_without_publishing(self):
        self.deployment_fixture()
        with self.deployment_store() as root:
            _, _, start = self.deployment_step(root, "start-release")
            self.client.access.probe_status[
                ("PUT", "/" + INDEX + "/_doc/authorization-probe")
            ] = 200
            with self.assertRaisesRegex(
                ValueError, "privilege_probe_failed"
            ) as raised:
                self.deployment_step(root, "prepare-gateway")
            evidence = raised.exception.query_verification
            receipt = evidence["receipt"]
            self.assertEqual("failed", evidence["status"])
            self.assertEqual("failed", evidence["checks"][0]["status"])
            self.assertEqual(
                "failed", json.loads((root / receipt).read_bytes())["status"]
            )
            summary = json.loads(self.proof_path(root).read_bytes())
            self.assertEqual(start["receipt"], summary["record"]["producer"])

    def test_verified_checks_do_not_publish_for_failed_or_unchecked_steps(
        self,
    ):
        self.deployment_fixture()
        for checked in (True, False):
            with (
                self.subTest(checked=checked),
                self.deployment_store() as root,
            ):
                _, _, start = self.deployment_step(root, "start-release")
                if checked:
                    with self.assertRaisesRegex(
                        RuntimeError, "fixture rejects"
                    ):
                        self.deployment_step(
                            root, "prepare-gateway", checks=1, reject=True
                        )
                else:
                    self.deployment_step(root, "prepare-gateway", checks=0)
                summary = json.loads(self.proof_path(root).read_bytes())
                self.assertEqual(
                    start["receipt"], summary["record"]["producer"]
                )

    def test_deployment_chain_cannot_cross_an_intervening_operation(self):
        self.deployment_fixture()

        @contextmanager
        def intervening(root):
            descriptor = private_io.open_directory(root)
            try:
                with product_state.operation(
                    product_state.StateStore(root, descriptor),
                    "start-inference",
                    self.context["plan"]["revision"],
                ):
                    pass
            finally:
                os.close(descriptor)
            yield

        self.assert_deployment_full_check("intervening operation", intervening)

    def test_deployment_reuse_detects_live_projection_drift_after_permissions(
        self,
    ):
        self.deployment_fixture()
        with self.deployment_store() as root:
            self.deployment_step(root, "start-release")
            row = self.client.projection.rows[0]["_source"]
            vectors = row[projection.filters.VECTOR_PATH]

            def drift(_):
                vectors[0]["vector"][0] = 2.0

            self.client.after_access = drift
            with self.assertRaisesRegex(ValueError, "vector_evidence_changed"):
                self.deployment_step(root, "prepare-gateway")

    def test_deployment_reuse_runs_live_permission_probes(self):
        self.deployment_fixture()
        with self.deployment_store() as root:
            self.deployment_step(root, "start-release")
            self.client.access.probe_status[
                ("PUT", "/" + INDEX + "/_doc/authorization-probe")
            ] = 200
            with self.assertRaisesRegex(ValueError, "privilege_probe_failed"):
                self.deployment_step(root, "prepare-gateway")

    def test_read_authority_rechecks_sealed_receipts_without_writes_or_http(
        self,
    ):
        self.prepare_authority()
        before = self.authority_snapshot()
        with (
            patch.object(
                connection,
                "materials",
                side_effect=AssertionError("admin HTTP material"),
            ),
            patch.object(query, "_write", side_effect=AssertionError("write")),
            patch.object(
                private_io,
                "write_file",
                side_effect=AssertionError("secret write"),
            ),
        ):
            report = query.read_authority(self.context)
        self.assertEqual(before, self.authority_snapshot())
        self.assertEqual([], self.client.projection.calls)
        self.assertEqual([], self.client.access.calls)
        self.runtime_mock.assert_not_called()
        self.assertEqual(INDEX, report["catalog_identity"]["physical_index"])
        self.assertEqual(self.runtime, report["runtime"])
        self.assertEqual(
            {access.SECRET_NAME, access.BINDING_NAME},
            set(report["credential_sha256"]),
        )
        self.assertNotIn(self.client.access.password, json.dumps(report))
        complete = json.loads((self.runs()[0] / "complete.json").read_text())
        self.assertEqual(
            execution.digest_record(
                {
                    **complete["reports"]["projection"],
                    "projection_updated_count": 0,
                }
            ),
            report["catalog_identity"]["projection_sha256"],
        )
        self.assertEqual(
            execution.digest_record(
                {**complete["reports"]["access"], "created": False}
            ),
            report["catalog_identity"]["access_sha256"],
        )

    def reuse_current_source(self):
        self.context["source_revision"] = "c" * 40
        self.source_mock.return_value = self.context["source_revision"]

    def test_cross_commit_authority_adds_origin_without_rewriting_old_evidence(
        self,
    ):
        self.prepare_authority()
        baseline = query.read_authority(self.context)
        self.assertNotIn("catalog_revision", baseline["catalog_identity"])
        before = self.authority_snapshot()
        self.reuse_current_source()
        reused = query.read_authority(self.context)
        self.assertEqual(
            {
                **baseline["catalog_identity"],
                "catalog_revision": self.context["plan"]["revision"],
            },
            reused["catalog_identity"],
        )
        self.assertEqual(baseline["runtime"], reused["runtime"])
        self.assertEqual(
            baseline["credential_sha256"], reused["credential_sha256"]
        )
        self.assertEqual(before, self.authority_snapshot())
        self.assertEqual([], self.client.projection.calls)
        self.assertEqual([], self.client.access.calls)

    def test_cross_commit_query_rechecks_without_rotation_or_import(
        self,
    ):
        self.prepare_authority()
        self.reuse_current_source()
        root = self.root / "query-access"
        credentials = {
            name: ((root / name).stat().st_ino, (root / name).read_bytes())
            for name in query.QUERY_FILES - {"ready.json"}
        }
        report = self.provision()
        self.assertEqual("query-ready", report["status"])
        self.assertEqual(self.context["plan"]["revision"], report["revision"])
        self.assertEqual(2, len(self.runs()))
        self.assertEqual([], self.client.access.admin_writes())
        self.assertTrue(
            all(
                method == "GET" or path.endswith("/_search")
                for method, path, _, _ in self.client.projection.calls
            )
        )
        for name, original in credentials.items():
            self.assertEqual(
                original,
                ((root / name).stat().st_ino, (root / name).read_bytes()),
            )
        self.assertEqual(
            self.context["plan"]["revision"],
            query.read_authority(self.context)["catalog_identity"][
                "catalog_revision"
            ],
        )

    def test_cross_commit_authority_checks_source_before_and_after_read(
        self,
    ):
        self.prepare_authority()
        self.reuse_current_source()
        current, origin = (
            self.context["source_revision"],
            self.context["plan"]["revision"],
        )
        before = self.authority_snapshot()
        for revisions in ([origin], [current, origin]):
            with self.subTest(revisions=revisions):
                self.source_mock.side_effect = revisions
                with self.assertRaisesRegex(
                    query.RuntimeError, "source_changed"
                ):
                    query.read_authority(self.context)
                self.assertEqual(before, self.authority_snapshot())

    def test_cross_commit_live_authority_still_rejects_acl_escalation(self):
        self.prepare_authority()
        self.reuse_current_source()
        self.client.access.probe_status[
            ("PUT", "/" + INDEX + "/_doc/authorization-probe")
        ] = 200
        before = self.authority_snapshot()
        with self.assertRaisesRegex(
            access.AccessError, "privilege_probe_failed"
        ):
            self.verify_authority()
        self.assertEqual(before, self.authority_snapshot())

    def test_cross_commit_live_authority_still_rejects_changed_vector_bytes(
        self,
    ):
        from search.planning import index_filters

        self.prepare_authority()
        self.reuse_current_source()
        self.client.projection.rows[0]["_source"][index_filters.VECTOR_PATH][
            0
        ]["vector"][0] = 2.0
        before = self.authority_snapshot()
        with self.assertRaisesRegex(
            query.RuntimeError, "vector_evidence_changed"
        ):
            self.verify_authority()
        self.assertEqual(before, self.authority_snapshot())

    def test_cross_commit_source_drift_retains_only_old_ready(
        self,
    ):
        self.prepare_authority()
        self.reuse_current_source()
        ready = self.root / "query-access" / "ready.json"
        before = ready.read_bytes()
        self.client.after_access = lambda _: setattr(
            self.source_mock, "return_value", self.context["plan"]["revision"]
        )
        with self.assertRaisesRegex(query.RuntimeError, "runtime_changed"):
            self.provision()
        self.assertEqual(before, ready.read_bytes())
        self.assertEqual(2, len(self.runs()))
        self.assertEqual(
            1, sum((run / "complete.json").exists() for run in self.runs())
        )

    def test_read_authority_never_creates_missing_evidence(self):
        patch.object(
            query.vectors,
            "read_complete_evidence",
            return_value=(self.gate, self.runtime, {}),
        ).start()
        with self.assertRaisesRegex(
            query.RuntimeError, "complete_evidence_missing"
        ):
            query.read_authority(self.context)
        self.assertEqual([], list(self.root.iterdir()))

    def test_read_authority_rejects_incomplete_history_instead_of_new_run(
        self,
    ):
        self.prepare_authority()
        pending = self.root / "query-operations" / ("0" * 32)
        pending.mkdir(mode=0o700)
        before = self.authority_snapshot()
        with self.assertRaisesRegex(query.RuntimeError, "recovery_required"):
            query.read_authority(self.context)
        self.assertEqual(before, self.authority_snapshot())

    def test_read_authority_rejects_changed_secret_and_complete_receipt(self):
        self.prepare_authority()
        secret = self.root / "query-access" / access.SECRET_NAME
        secret.write_bytes(b"9" * 64 + b"\n")
        with self.assertRaisesRegex(query.RuntimeError, "receipt_changed"):
            query.read_authority(self.context)

    def test_read_authority_rejects_ready_digest_and_projection_integer_bool(
        self,
    ):
        self.prepare_authority()
        ready_path = self.root / "query-access/ready.json"
        ready = json.loads(ready_path.read_text())
        self.replace_record(ready_path, {**ready, "complete_sha256": "0" * 64})
        with self.assertRaisesRegex(query.RuntimeError, "receipt_changed"):
            query.read_authority(self.context)
        self.replace_record(ready_path, ready)
        complete_path = self.runs()[0] / "complete.json"
        complete = json.loads(complete_path.read_text())
        complete["reports"]["projection"]["projection_verified"] = 1
        self.replace_record(complete_path, complete)
        with self.assertRaisesRegex(query.RuntimeError, "report_invalid"):
            query.read_authority(self.context)

    def test_read_authority_rejects_vector_gate_drift_and_dirty_source(self):
        self.prepare_authority()
        self.gate["after_state_sha256"] = "0" * 64
        with self.assertRaisesRegex(query.RuntimeError, "identity_changed"):
            query.read_authority(self.context)
        with patch.object(
            query, "require_clean_revision", return_value="f" * 40
        ):
            with self.assertRaisesRegex(query.RuntimeError, "source_changed"):
                query.read_authority(self.context)

    def test_live_authority_uses_host_snapshot_without_baseline_peer_bypass(
        self,
    ):
        self.prepare_authority()
        self.network["Containers"]["8" * 64] = {"IPv4Address": "172.19.0.8/16"}
        observer_calls = []

        def observer(context):
            self.assertIs(context, self.context)
            self.assertIn("8" * 64, self.network["Containers"])
            observer_calls.append(True)
            return self.proof, self.containers, self.network

        before = self.authority_snapshot()
        with query.phase_timer.recording() as timings:
            report = self.verify_authority(observer)
        self.assertEqual(2, timings["query_projection"]["count"])
        self.assertEqual(2, timings["query_permissions"]["count"])
        self.assertEqual(2, timings["query_sealed_authority"]["count"])
        self.assertEqual(1, timings["query_transport_setup"]["count"])
        self.assertEqual(2, len(observer_calls))
        self.assertEqual(before, self.authority_snapshot())
        self.assertEqual([], self.client.access.admin_writes())
        self.runtime_mock.assert_not_called()
        self.assertEqual(report, query.read_authority(self.context))
        self.materials_mock.assert_called_with(self.context)

    def test_live_authority_rejects_failed_denial_probe(self):
        self.prepare_authority()
        self.client.access.probe_status[
            ("PUT", "/" + INDEX + "/_doc/authorization-probe")
        ] = 200
        with self.assertRaisesRegex(
            access.AccessError, "privilege_probe_failed"
        ):
            self.verify_authority()

    def test_cutover_preflight_uses_query_credentials_without_writes(
        self,
    ):
        self.prepare_authority()
        before = self.authority_snapshot()

        def verify():
            return query.verify_preflight(
                self.context,
                observe_runtime=lambda _: (
                    self.proof,
                    self.containers,
                    self.network,
                ),
                opensearch_factory=self.os_factory,
                deadline=None,
            )

        self.assertEqual(query.read_authority(self.context), verify())
        self.assertEqual(before, self.authority_snapshot())
        self.assertTrue(
            all(
                call[0] in {"POST", "GET"} for call in self.client.access.calls
            )
        )
        self.client.access.probe_status[("POST", f"/{INDEX}/_search")] = 401
        with self.assertRaisesRegex(query.RuntimeError, "query_read_probe"):
            verify()

    def test_final_live_access_checks_denial_without_scanning_projection(self):
        self.prepare_authority()
        authority = self.verify_authority()
        self.client.projection.calls.clear()
        self.client.access.probe_status[
            ("PUT", "/" + INDEX + "/_doc/authorization-probe")
        ] = 200
        deadline = time.monotonic() + 5
        factory = Mock(return_value=self.client)
        with self.assertRaisesRegex(
            access.AccessError, "privilege_probe_failed"
        ):
            query.verify_live_access(
                self.context,
                authority,
                (self.proof, self.containers, self.network),
                deadline=deadline,
                opensearch_factory=factory,
            )
        factory.assert_called_once_with(
            *self.factory_calls[-1][1:], deadline=deadline
        )
        self.assertEqual([], self.client.projection.calls)

    def test_full_authority_passes_the_operation_deadline_to_opensearch(self):
        self.prepare_authority()
        deadline = time.monotonic() + 20
        factory = Mock(return_value=self.client)
        query.verify_authority(
            self.context,
            observe_runtime=lambda _: (
                self.proof,
                self.containers,
                self.network,
            ),
            deadline=deadline,
            opensearch_factory=factory,
        )
        factory.assert_called_once_with(
            *self.factory_calls[-1][1:], deadline=deadline
        )

    def test_live_authority_rechecks_projection_after_query_probes(self):
        self.prepare_authority()

        def change_projection(_):
            from search.planning import index_filters

            self.client.projection.rows[0]["_source"][
                index_filters.VECTOR_PATH
            ][0]["vector"][0] = 2.0

        self.client.after_access = change_projection
        with self.assertRaisesRegex(
            query.RuntimeError, "permissions_or_projection_changed"
        ):
            self.verify_authority()

    def test_live_authority_rechecks_credentials_after_query_probes(self):
        self.prepare_authority()
        self.client.after_access = lambda _: (
            self.root / "query-access" / access.SECRET_NAME
        ).write_bytes(b"9" * 64 + b"\n")
        with self.assertRaisesRegex(
            ValueError, "secret_changed|receipt_changed"
        ):
            self.verify_authority()

    def test_live_authority_rechecks_host_observer_after_http(self):
        self.prepare_authority()
        changed = {**self.proof, "network_id": "0" * 64}
        observations = iter(
            (
                (self.proof, self.containers, self.network),
                (changed, self.containers, self.network),
            )
        )
        with self.assertRaisesRegex(query.RuntimeError, "runtime_changed"):
            self.verify_authority(lambda _: next(observations))

    def clocked_transport(self, tick):
        clients = []
        self.clock_inputs = []

        def factory(peer, ca, admin):
            self.clock_inputs.append((peer, ca, admin))
            client = transport.OpenSearchClient(
                peer, ca, admin, clock=lambda: tick[0]
            )
            clients.append(client)
            self.clock_trace.append(
                ("client", tick[0], client._started, client._deadline)
            )
            return client

        def connect(_peer, *, context, timeout):
            self.assertIsNotNone(context)
            self.assertTrue(0 < timeout <= 20)
            channel = Mock()

            def request(method, path, *, body, headers):
                encoded = headers["Authorization"].split(" ", 1)[1]
                user, password = (
                    base64.b64decode(encoded).decode().split(":", 1)
                )
                kwargs = (
                    {}
                    if user == "admin"
                    else dict(username=user, password=password)
                )
                if path.endswith("/_bulk"):
                    payload = body.decode()
                    kwargs["ndjson"] = True
                else:
                    payload = None if body is None else json.loads(body)
                status, value = self.client.request(
                    method, path, payload, **kwargs
                )
                channel.getresponse.return_value = Response(
                    b"" if value is None else private_io.canonical(value),
                    status=status,
                )

            channel.request.side_effect = request
            return channel

        patch.object(transport.ssl, "SSLContext").start()
        patch.object(
            transport, "_PinnedHTTPSConnection", side_effect=connect
        ).start()
        timers = patch.object(transport.threading, "Timer").start()
        return factory, clients, timers

    def phase_window(self, *, repeat):
        if repeat:
            self.provision()
        tick = [0.0]
        self.clock_trace = []
        factory, clients, timers = self.clocked_transport(tick)

        def query_elapsed(*_args, **_kwargs):
            tick[0] = 590.0
            self.clock_trace.append(("query-complete", tick[0]))
            return self.context["plan"]["revision"]

        def export(_context, client, _scan, _ready):
            self.clock_trace.append(("export-start", tick[0]))
            client.request("GET", "/" + INDEX + "/_mapping")
            tick[0] += 590.0
            self.clock_trace.append(("export-end", tick[0]))
            client.request("GET", "/" + INDEX + "/_mapping")
            return {"status": "exported", "cached_count": 2}

        self.source_mock.side_effect = query_elapsed
        self.cache_mock.side_effect = export
        result = query._provision(self.context, factory)
        self.assertEqual("query-ready", result["status"])
        self.assertEqual(2, len(clients))
        self.assertIsNot(clients[0], clients[1])
        self.assertEqual([0.0, 590.0], [c._started for c in clients])
        self.assertEqual([600.0, 1190.0], [c._deadline for c in clients])
        self.assertTrue(
            all(0 < call.args[0] <= 20 for call in timers.call_args_list)
        )

    def test_cold_query_and_export_have_independent_http_windows(self):
        self.phase_window(repeat=False)

    def test_ready_repeat_and_export_have_independent_http_windows(self):
        self.phase_window(repeat=True)

    def native_export_context(self):
        old_project = self.context["plan"]["project"]
        revision = self.context["plan"]["revision"]
        slot = self.root / (self.bundle.bundle_id[:12] + "-" + revision[:12])
        slot.mkdir(mode=0o700)
        self.root = slot
        self.context.update(root=slot, data=slot)
        self.context["plan"].update(
            project="depositar-ai-catalog-" + slot.name,
            bundle_path=str(
                next(
                    path
                    for path in (
                        Path(self.bundle_temp.name) / "bundles"
                    ).iterdir()
                    if path.is_dir()
                )
            ),
            source_sha256=PROFILE["fess_sources"],
        )
        self.context["compose"] = {
            "services": {
                "fess-search": {
                    "build": {"args": PROFILE["fess_build_arguments"]},
                    "environment": PROFILE["fess_environment"],
                },
                "ollama-embedding": {
                    "image": PROFILE["embedding_image"],
                    "environment": PROFILE["embedding_environment"],
                },
            }
        }
        self.context["plan"]["compose_sha256"] = execution.digest_record(
            self.context["compose"]
        )
        for container in self.containers:
            networks = container["NetworkSettings"]["Networks"]
            networks[self.context["plan"]["project"] + "_search_backend"] = (
                networks.pop(old_project + "_search_backend")
            )
        identity = execution.catalog_identity(self.context)
        self.runtime.update(identity)
        recipe = {
            **identity,
            "embedding_model": PROFILE["model"],
            "embedding_manifest_sha256": PROFILE["model_manifest_sha256"],
            "dimensions": PROFILE["dimensions"],
        }
        self.gate.update(
            **identity,
            runtime_sha256=execution.digest_record(self.runtime),
            recipe_sha256=execution.digest_record(recipe),
        )
        (slot / "vector-operations").mkdir(mode=0o700)
        for path, value in (
            (slot / "plan.json", self.context["plan"]),
            (slot / "compose.json", self.context["compose"]),
            (slot / "vector-operations/recipe.json", recipe),
        ):
            self.replace_record(path, value)
        patch.object(reuse, "_profile", return_value=PROFILE).start()
        self.cache_mock.side_effect = EXPORT_CACHE

    def native_export_window(self, elapsed, *, invoke=None):
        self.native_export_context()
        tick = [0.0]
        self.clock_trace = []
        factory, clients, _timers = self.clocked_transport(tick)
        self.export_clients = clients
        self.export_snapshot = {}

        def query_elapsed(*_args, **_kwargs):
            tick[0] = 590.0
            return self.context["plan"]["revision"]

        original_write = reuse._write

        def write(path, value, **kwargs):
            digest = original_write(path, value, **kwargs)
            if len(path.stem) == 64 and not self.export_snapshot:
                self.assertFalse((path.parent / "manifest.json").exists())
                paths = [path, path.parent / "export-started.json"] + [
                    self.root / "query-access" / name
                    for name in query.QUERY_FILES
                ]
                self.export_snapshot.update(
                    (p, (p.stat().st_ino, p.read_bytes())) for p in paths
                )
                tick[0] += elapsed
            return digest

        self.source_mock.side_effect = query_elapsed
        patch.object(reuse, "_write", side_effect=write).start()
        return (
            query._provision(self.context, factory)
            if invoke is None
            else invoke(factory)
        )

    def test_real_export_uses_its_own_window_and_publishes_manifest_last(self):
        result = self.native_export_window(590.0)
        self.assertEqual("query-ready", result["status"])
        self.assertEqual(2, result["vector_cache"]["cached_documents"])
        self.assertEqual(2, len(self.export_clients))
        self.assertEqual(
            [("172.19.0.3", b"sealed-ca", "a" * 64)] * 2,
            self.clock_inputs,
        )
        manifest = self.root / "vector-cache/manifest.json"
        self.assertTrue(manifest.exists())
        for path, state in self.export_snapshot.items():
            self.assertEqual(state, (path.stat().st_ino, path.read_bytes()))
        self.assertEqual(2, json.loads(manifest.read_bytes())["cached_count"])

    def test_export_own_deadline_keeps_ready_and_partial_objects(self):
        with self.assertRaisesRegex(
            query.RuntimeError, "reuse_export_invalid"
        ):
            self.native_export_window(601.0)
        self.assertEqual(2, len(self.export_clients))
        self.assertEqual(1, self.cache_mock.call_count)
        self.assertTrue(self.export_snapshot)
        self.assertFalse((self.root / "vector-cache/manifest.json").exists())
        for path, state in self.export_snapshot.items():
            self.assertEqual(state, (path.stat().st_ino, path.read_bytes()))
        objects = [
            path
            for path in (self.root / "vector-cache").iterdir()
            if len(path.stem) == 64
        ]
        self.assertTrue(objects)
        for path in objects:
            self.assertEqual(0o400, path.stat().st_mode & 0o777)
            self.assertEqual(
                path.stem, hashlib.sha256(path.read_bytes()).hexdigest()
            )

    def test_export_deadline_never_publishes_product_query_candidate(self):
        store = Mock()

        def invoke(factory):
            with (
                patch.object(lifecycle, "_require_revision"),
                patch.object(
                    lifecycle, "operation", return_value=nullcontext({})
                ),
                patch.object(lifecycle, "_candidate", return_value={}),
                patch.object(
                    lifecycle, "_index_plan", return_value=self.context["plan"]
                ),
                patch.object(
                    query,
                    "provision",
                    side_effect=lambda *_args, **_kwargs: query._provision(
                        self.context, factory
                    ),
                ),
            ):
                return lifecycle._prepare_query_locked(
                    None,
                    store,
                    self.context["plan"]["revision"],
                    repo_root=self.root,
                )

        with self.assertRaisesRegex(
            query.RuntimeError, "reuse_export_invalid"
        ):
            self.native_export_window(601.0, invoke=invoke)
        store.write.assert_not_called()
        self.assertEqual(2, len(self.export_clients))
        self.assertTrue((self.root / "query-access/ready.json").exists())
        self.assertFalse((self.root / "vector-cache/manifest.json").exists())

    def cutover_drift(self, change, diagnostic):
        original_write = query._write
        calls_at_cutover = []

        def write(root, name, value, **kwargs):
            original_write(root, name, value, **kwargs)
            if name == "ready.json":
                calls_at_cutover.extend(
                    (
                        len(self.client.projection.calls),
                        len(self.client.access.calls),
                    )
                )
                change()

        with (
            patch.object(query, "_write", side_effect=write),
            self.assertRaisesRegex(ValueError, diagnostic),
        ):
            self.provision()
        self.assertEqual(1, len(self.factory_calls))
        self.cache_mock.assert_not_called()
        self.assertEqual(
            calls_at_cutover,
            [len(self.client.projection.calls), len(self.client.access.calls)],
        )
        self.assertTrue((self.root / "query-access/ready.json").exists())
        self.assertFalse((self.root / "vector-cache/manifest.json").exists())

    def test_source_drift_at_export_cutover_blocks_second_client(self):
        self.cutover_drift(
            lambda: setattr(self.source_mock, "return_value", "9" * 40),
            "runtime_changed",
        )

    def test_runtime_drift_at_export_cutover_blocks_second_client(self):
        self.cutover_drift(
            lambda: setattr(
                self.runtime_mock,
                "return_value",
                ({**self.runtime, "network_id": "9" * 64}, {}),
            ),
            "runtime_changed",
        )

    def test_peer_drift_at_export_cutover_blocks_second_client(self):
        def change():
            cid = self.runtime["container_ids"]["opensearch-search"]
            name = self.context["plan"]["project"] + "_search_backend"
            self.containers[1]["NetworkSettings"]["Networks"][name][
                "IPAddress"
            ] = "172.19.0.8"
            self.network["Containers"][cid]["IPv4Address"] = "172.19.0.8/16"

        self.cutover_drift(change, "runtime_changed")

    def test_admin_drift_at_export_cutover_blocks_second_client(self):
        self.cutover_drift(
            lambda: setattr(
                self.materials_mock, "return_value", ("9" * 64, b"sealed-ca")
            ),
            "secret_changed",
        )

    def test_ca_drift_at_export_cutover_blocks_second_client(self):
        self.cutover_drift(
            lambda: setattr(
                self.materials_mock, "return_value", ("a" * 64, b"changed-ca")
            ),
            "secret_changed",
        )

    def test_query_secret_drift_at_export_cutover_blocks_second_client(self):
        self.cutover_drift(
            lambda: (
                self.root / "query-access" / access.SECRET_NAME
            ).write_bytes(b"9" * 64 + b"\n"),
            "secret_changed",
        )

    def test_query_binding_drift_at_export_cutover_blocks_second_client(self):
        path = self.root / "query-access" / access.BINDING_NAME

        def change():
            binding = json.loads(path.read_bytes())
            binding["bundle_id"] = "9" * 64
            self.replace_record(path, binding)

        self.cutover_drift(change, "binding_changed")

    def test_export_vector_drift_cannot_publish_manifest_or_retry(self):
        self.native_export_context()

        def factory(peer, ca, admin):
            client = self.os_factory(peer, ca, admin)
            if len(self.factory_calls) == 2:
                self.client.projection.rows[0]["_source"][
                    "content_chunk_vector"
                ][0]["vector"][0] = 2.0
            return client

        with self.assertRaisesRegex(
            query.RuntimeError, "reuse_export_invalid"
        ):
            query._provision(self.context, factory)
        self.assertEqual(2, len(self.factory_calls))
        self.assertEqual(1, self.cache_mock.call_count)
        self.assertTrue((self.root / "query-access/ready.json").exists())
        self.assertTrue(
            (self.root / "vector-cache/export-started.json").exists()
        )
        self.assertFalse((self.root / "vector-cache/manifest.json").exists())


if __name__ == "__main__":
    unittest.main()

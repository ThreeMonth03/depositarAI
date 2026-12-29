"""Tiny offline model fixtures exercise persistence without downloading
weights.
"""

import hashlib
import io
import json
import os
import re
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from threading import Event, Timer
from types import SimpleNamespace
from unittest.mock import ANY, MagicMock, Mock, patch

from depositarai.operations.models import preparation as models


class BlobResponse(io.BytesIO):
    # The bytes that the server still owes.
    length = 0

    def isclosed(self):
        return self.closed


@contextmanager
def blob_response(response, channel=None):
    with response:
        yield response, Mock() if channel is None else channel


class ModelFetchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.stage = self.root / "stage"
        self.stage.mkdir(mode=0o700)
        self.manifests = self.root / "pins"
        self.config = b"example config"
        self.weights = b"example weights"
        self.model = "example:one"
        self.pins = {
            self.model: self.write_manifest(
                self.model, self.config, self.weights
            )
        }
        for name, value in (
            ("PINNED_MANIFESTS", self.manifests),
            ("PINS", self.pins),
        ):
            patcher = patch.object(models, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    @staticmethod
    def digest(data):
        return hashlib.sha256(data).hexdigest()

    def blob_path(self, data):
        return self.stage / "blobs" / ("sha256-" + self.digest(data))

    def write_manifest(self, model, config, *layers):
        name, tag = model.split(":")
        path = self.manifests / name / (tag + ".json")
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = json.dumps(
            {
                "schemaVersion": 2,
                "config": self.descriptor(config),
                "layers": [self.descriptor(layer) for layer in layers],
            }
        ).encode()
        path.write_bytes(raw)
        return self.digest(raw)

    def descriptor(self, data):
        return {"digest": "sha256:" + self.digest(data), "size": len(data)}

    def test_failed_fetch_resumes_and_feeds_copy_and_verify(self):
        opener = Mock(
            side_effect=[
                blob_response(BlobResponse(self.config)),
                KeyboardInterrupt,
            ]
        )
        with self.assertRaises(KeyboardInterrupt):
            models.fetch(self.stage, open_blob=opener)
        self.assertEqual(
            list(self.blob_path(self.config).parent.iterdir()),
            [self.blob_path(self.config)],
        )
        self.assertFalse((self.stage / "manifests").exists())

        opener = Mock(return_value=blob_response(BlobResponse(self.weights)))
        staged = models.fetch(self.stage, open_blob=opener)
        opener.assert_called_once_with(
            self.model, self.digest(self.weights), ANY
        )
        copied = self.root / "copied"
        models.prepare(self.stage, copied)
        self.assertEqual(models.verify(copied), {"schema": 1, **staged})

    def test_answer_alone_resumes_and_rejects_changed_weights(self):
        self.pins[models.SCOPE_MODEL] = "0" * 64
        opener = Mock(
            side_effect=[
                blob_response(BlobResponse(self.config)),
                KeyboardInterrupt,
                blob_response(BlobResponse(self.weights)),
            ]
        )
        with patch.object(models, "ANSWER_MODEL", self.model):
            with self.assertRaises(KeyboardInterrupt):
                models.fetch(self.stage, open_blob=opener, answer_only=True)
            self.assertFalse((self.stage / "manifests").exists())
            result = models.fetch(
                self.stage, open_blob=opener, answer_only=True
            )
            self.assertEqual(
                result["models"], {self.model: self.pins[self.model]}
            )
            self.assertEqual(opener.call_count, 3)
            self.blob_path(self.weights).chmod(0o600)
            self.blob_path(self.weights).write_bytes(b"x" * len(self.weights))
            with self.assertRaisesRegex(ValueError, "digest mismatch"):
                models.fetch(self.stage, open_blob=opener, answer_only=True)
            self.assertEqual(opener.call_count, 3)

    def test_checks_all_pins_before_download_or_write(self):
        self.write_manifest("example:two", self.config, self.weights)
        self.pins["example:two"] = "0" * 64
        opener = Mock()
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            models.fetch(self.stage, open_blob=opener)
        opener.assert_not_called()
        self.assertEqual(list(self.stage.iterdir()), [])

    def test_api_fetch_imports_scope_gguf_and_reuses_base_registry_layers(
        self,
    ):
        shared_layer = b"example template"
        scope = models.SCOPE_MODEL
        self.pins[scope] = self.write_manifest(
            scope, self.config, self.weights, shared_layer
        )
        scope_manifest = self.manifests / (models._model_path(scope) + ".json")
        scope_manifest.with_suffix(".config.json").write_bytes(self.config)
        del self.pins[self.model]
        source = self.root / "scope.gguf"
        opener = Mock()
        with patch.object(
            models, "SCOPE_WEIGHTS_DIGEST", self.digest(self.weights)
        ):
            source.write_bytes(b"!" + self.weights[1:])
            with self.assertRaisesRegex(ValueError, "digest mismatch"):
                models.fetch(self.stage, source=source, open_blob=opener)
            opener.assert_not_called()
            self.assertFalse((self.stage / "manifests").exists())

            source.write_bytes(self.weights)
            opener.return_value = blob_response(BlobResponse(shared_layer))
            staged = models.fetch(self.stage, source=source, open_blob=opener)

        opener.assert_called_once_with(
            models.SCOPE_BASE_REGISTRY_MODEL, self.digest(shared_layer), ANY
        )
        copied = self.root / "copied"
        models.prepare(self.stage, copied)
        self.assertEqual(models.verify(copied), {"schema": 1, **staged})

    def test_local_embedding_import_checks_weights_and_both_manifests(self):
        params = b'{"num_ctx":2048}'
        expected = self.write_manifest(
            self.model, self.config, self.weights, params
        )
        model_pins = self.manifests / self.model.split(":")[0]
        (model_pins / "config.json").write_bytes(self.config)
        (model_pins / "params.json").write_bytes(params)
        # So Git writes them on Ubuntu, where each account has its own group.
        for file in model_pins.iterdir():
            file.chmod(0o664)
        source = self.root / "text-q8.gguf"
        with (
            patch.object(models.embedding, "MODEL", self.model),
            patch.object(models.embedding, "MODEL_DIGEST", expected),
            patch.object(
                models.embedding, "WEIGHTS_DIGEST", self.digest(self.weights)
            ),
        ):
            source.touch(0o600)
            source.write_bytes(b"!" + self.weights[1:])
            with self.assertRaisesRegex(ValueError, "digest mismatch"):
                models.import_embedding(source, self.stage)
            self.assertFalse((self.stage / "manifests").exists())
            source.write_bytes(self.weights)
            source.chmod(0o664)
            with self.assertRaisesRegex(ValueError, "unsafe source file"):
                models.import_embedding(source, self.stage)
            source.chmod(0o600)
            staged = models.import_embedding(source, self.stage)
        self.assertEqual(staged["models"], {self.model: expected})
        self.assertLessEqual(
            set(models.embedding_manifest_paths(self.model)),
            staged["files"].keys(),
        )
        for name, item in staged["files"].items():
            models.checked_file(
                self.stage / name, item["sha256"], item["bytes"]
            )

    def test_bad_blob_leaves_no_temporary_file_or_manifest(self):
        for data, reason in (
            (self.config[:-1], "size"),
            (self.config + b"!", "size"),
            (b"!" + self.config[1:], "digest"),
        ):
            with self.subTest(reason=reason, length=len(data)):
                opener = Mock(return_value=blob_response(BlobResponse(data)))
                with self.assertRaisesRegex(ValueError, reason + " mismatch"):
                    models.fetch(self.stage, open_blob=opener)
                opener.assert_called_once()
                self.assertEqual(list((self.stage / "blobs").iterdir()), [])
                self.assertFalse((self.stage / "manifests").exists())

    def test_corrupt_cached_blob_fails_before_download(self):
        cached = self.blob_path(self.config)
        cached.parent.mkdir(mode=0o700)
        data = b"!" + self.config[1:]
        cached.write_bytes(data)
        opener = Mock()
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            models.fetch(self.stage, open_blob=opener)
        opener.assert_not_called()
        self.assertEqual(cached.read_bytes(), data)

    def test_read_timeout_has_bounded_retries_and_removes_partials(self):
        def interrupted(_model, _digest, _deadline):
            stream = BlobResponse(self.config)
            stream.read1 = Mock(side_effect=[self.config[:2], TimeoutError])
            return blob_response(stream)

        opener = Mock(side_effect=interrupted)
        with (
            patch.object(models.time, "sleep") as sleep,
            self.assertRaisesRegex(models.BlobTransportError, "read failed"),
        ):
            models.fetch(self.stage, open_blob=opener)
        self.assertEqual(opener.call_count, 3)
        self.assertEqual(
            len({call.args[2] for call in opener.call_args_list}), 1
        )
        self.assertEqual(sleep.call_count, 2)
        self.assertEqual(list((self.stage / "blobs").iterdir()), [])

    def test_a_download_that_ends_early_starts_again(self):
        cut = BlobResponse(self.config[:2])
        cut.length = len(self.config) - 2
        opener = Mock(
            side_effect=[
                blob_response(cut),
                blob_response(BlobResponse(self.config)),
                blob_response(BlobResponse(self.weights)),
            ]
        )
        with patch.object(models.time, "sleep"):
            models.fetch(self.stage, open_blob=opener)
        self.assertEqual(self.blob_path(self.config).read_bytes(), self.config)

    def test_eof_read_crossing_deadline_rejects_complete_blob(self):
        clock = Mock(return_value=0)
        channel = Mock()
        response = BlobResponse(self.config)

        def read(size):
            block = BlobResponse.read1(response, size)
            clock.return_value = 8 if block else 11
            return block

        response.read1 = Mock(side_effect=read)
        opener = Mock(return_value=blob_response(response, channel))
        with (
            patch.object(models.time, "monotonic", clock),
            patch.object(models, "BLOB_TIMEOUT", 10),
            self.assertRaisesRegex(TimeoutError, "deadline expired"),
        ):
            models.fetch(self.stage, open_blob=opener)
        opener.assert_called_once_with(
            self.model, self.digest(self.config), 10
        )
        self.assertEqual(
            [call.args[0] for call in channel.settimeout.call_args_list],
            [10, 2],
        )
        self.assertEqual(list((self.stage / "blobs").iterdir()), [])
        self.assertFalse((self.stage / "manifests").exists())

    def test_staging_deadline_checked_after_fsync(self):
        clock = Mock(return_value=0)
        opener = Mock(return_value=blob_response(BlobResponse(self.config)))

        def sync(_descriptor):
            clock.return_value = 11

        self.blob_path(self.config).parent.mkdir(mode=0o700)
        with (
            patch.object(models.time, "monotonic", clock),
            patch.object(models, "BLOB_TIMEOUT", 10),
            patch.object(models.os, "fsync", side_effect=sync),
            self.assertRaisesRegex(TimeoutError, "deadline expired"),
        ):
            models.fetch(self.stage, open_blob=opener)
        self.assertEqual(list((self.stage / "blobs").iterdir()), [])

    def test_publication_preserves_concurrent_destination(self):
        destination = self.blob_path(self.config)
        winner = b"other writer's bytes"
        opener = Mock(
            side_effect=[
                blob_response(BlobResponse(data))
                for data in (self.config, self.weights)
            ]
        )

        def race(operation):
            def publish(source, target, **kwargs):
                if target == destination.name:
                    destination.write_bytes(winner)
                operation(source, target, **kwargs)

            return publish

        with (
            patch.object(models.os, "link", side_effect=race(os.link)),
            patch.object(models.os, "rename", side_effect=race(os.rename)),
            self.assertRaisesRegex(FileExistsError, "destination appeared"),
        ):
            models.fetch(self.stage, open_blob=opener)
        opener.assert_called_once()
        self.assertEqual(destination.read_bytes(), winner)
        self.assertEqual(list(destination.parent.iterdir()), [destination])
        self.assertFalse((self.stage / "manifests").exists())

    def test_publication_uses_verified_inode_if_temporary_name_changes(self):
        destination = self.blob_path(self.config)
        publish_file = models._publish_stage_file
        opener = Mock(
            side_effect=[
                blob_response(BlobResponse(data))
                for data in (self.config, self.weights)
            ]
        )

        def publish(parent, leaf, descriptor):
            if leaf == destination.name:
                (temporary,) = destination.parent.glob(".fetch-*")
                retained = temporary.with_suffix(".retained")
                temporary.rename(retained)
                temporary.write_bytes(b"replacement")
                publish_file(parent, leaf, descriptor)
                retained.unlink()
            else:
                publish_file(parent, leaf, descriptor)

        with patch.object(models, "_publish_stage_file", side_effect=publish):
            models.fetch(self.stage, open_blob=opener)
        self.assertEqual(destination.read_bytes(), self.config)
        self.assertEqual(destination.stat().st_nlink, 1)


class RegistryTests(unittest.TestCase):
    def test_vendored_manifest_bytes_match_product_pins(self):
        for model, pin in {
            **models.PINS,
            models.embedding.MODEL: models.embedding.MODEL_DIGEST,
        }.items():
            with self.subTest(model=model):
                path = models.PINNED_MANIFESTS / (
                    model.replace(":", "/") + ".json"
                )
                self.assertEqual(
                    hashlib.sha256(path.read_bytes()).hexdigest(), pin
                )

    def test_scope_modelfile_matches_pinned_layers(self):
        scope = models.PINNED_MANIFESTS / models.SCOPE_MODEL.replace(":", "/")
        manifest = json.loads(scope.with_suffix(".json").read_bytes())
        config = scope.with_suffix(".config.json").read_bytes()
        recipe = scope.with_name("Modelfile").read_bytes()
        match = re.fullmatch(
            rb"FROM \./ministral-r16-q4_k_m\.gguf\n"
            rb'TEMPLATE """(.*?)"""\n'
            rb'LICENSE """(.*?)"""\n'
            rb'PARSER """([^"]+)"""\n'
            rb"((?:PARAMETER [^\n]+\n)+)",
            recipe,
            re.DOTALL,
        )
        assert match is not None
        template, license_text, parser, parameter_lines = match.groups()
        parameters = {}
        for line in parameter_lines.decode().splitlines():
            _, key, value = line.split(maxsplit=2)
            self.assertNotIn(key, parameters)
            parameters[key] = json.loads(value)
        params = (
            json.dumps(parameters, sort_keys=True, separators=(",", ":"))
            + "\n"
        ).encode()

        layers = {entry["mediaType"]: entry for entry in manifest["layers"]}
        for data, descriptor in (
            (config, manifest["config"]),
            (template, layers["application/vnd.ollama.image.template"]),
            (license_text, layers["application/vnd.ollama.image.license"]),
            (params, layers["application/vnd.ollama.image.params"]),
        ):
            with self.subTest(layer=descriptor["mediaType"]):
                self.assertEqual(len(data), descriptor["size"])
                self.assertEqual(
                    "sha256:" + hashlib.sha256(data).hexdigest(),
                    descriptor["digest"],
                )
        settings = json.loads(config)
        self.assertEqual(parser.decode(), settings["parser"])
        self.assertEqual(
            [entry["digest"] for entry in manifest["layers"]],
            settings["rootfs"]["diff_ids"],
        )

    def test_registry_redirect_only_to_allowed_https_hosts(self):
        cdn = "dd20bb891979d25aebc8bec07b2b3bbc.r2.cloudflarestorage.com"
        digest = "a" * 64
        deadline = 20
        for location, allowed in (
            (f"https://{cdn}/blob?signature=example", True),
            (f"http://{cdn}/blob", False),
            ("https://example.test/blob", False),
            (f"https://{cdn}@example.test/blob", False),
            (f"https://{cdn}:8443/blob", False),
        ):
            with self.subTest(location=location):
                registry = self.connection(307, location)
                storage = self.connection(200)
                with (
                    patch.object(models.time, "monotonic", return_value=0),
                    patch.object(
                        models,
                        "_RegistryConnection",
                        side_effect=[registry, storage],
                    ) as connect,
                ):
                    if allowed:
                        with models._registry_blob(
                            "example:one", digest, deadline
                        ):
                            pass
                        self.assertEqual(connect.call_count, 2)
                        self.assertEqual(
                            connect.call_args.args, (cdn, deadline)
                        )
                        self.assertEqual(
                            storage.request.call_args.args,
                            ("GET", "/blob?signature=example"),
                        )
                    else:
                        with self.assertRaisesRegex(ValueError, "allowlist"):
                            with models._registry_blob(
                                "example:one", digest, deadline
                            ):
                                self.fail("unexpected registry response")
                        self.assertEqual(connect.call_count, 1)
                self.assertEqual(
                    registry.request.call_args.args,
                    ("GET", f"/v2/library/example/blobs/sha256:{digest}"),
                )
                registry.finish.assert_called_once()

    def test_registry_aborts_a_blocked_header_read(self):
        connection = self.connection(200)
        clock = Mock(return_value=0.0)
        deadline = 0.15
        reading = Event()
        aborted = Event()
        connection.abort.side_effect = aborted.set

        def blocked_headers():
            reading.set()
            self.assertTrue(aborted.wait(2), "socket was not aborted")
            raise OSError("socket aborted")

        def watchdog_after_read(delay, abort):
            self.assertEqual(deadline, delay)

            def expire():
                if reading.wait(2):
                    clock.return_value = deadline
                    abort()

            return Timer(0, expire)

        connection.getresponse.side_effect = blocked_headers
        with (
            patch.object(
                models, "_RegistryConnection", return_value=connection
            ),
            patch.object(models, "time", SimpleNamespace(monotonic=clock)),
            patch.object(models, "Timer", side_effect=watchdog_after_read),
            self.assertRaisesRegex(TimeoutError, "deadline expired"),
            models._registry_blob("example:one", "a" * 64, deadline),
        ):
            self.fail("accepted an expired response")
        connection.getresponse.assert_called_once()
        connection.abort.assert_called_once()
        connection.finish.assert_called_once()

    def test_stalled_dns_cannot_hold_the_registry_past_deadline(self):
        release = Event()
        entered, resolved = Event(), Event()
        deadline = 0.15
        clock = Mock(return_value=0.0)
        future = models.Future()
        wait = future.result

        def wait_for_dns(timeout=None):
            self.assertEqual(deadline, timeout)
            self.assertTrue(entered.wait(2))
            try:
                return wait(timeout)
            finally:
                clock.return_value = deadline

        def resolve(*args, **kwargs):
            entered.set()
            release.wait(2)
            resolved.set()
            return []

        connection = models._RegistryConnection(models.REGISTRY, deadline)
        with (
            patch.object(
                models, "_RegistryConnection", return_value=connection
            ),
            patch.object(models.socket, "getaddrinfo", side_effect=resolve),
            patch.object(models, "time", SimpleNamespace(monotonic=clock)),
            patch.object(models, "Future", return_value=future),
            patch.object(future, "result", side_effect=wait_for_dns),
        ):
            try:
                with self.assertRaisesRegex(TimeoutError, "deadline expired"):
                    with models._registry_blob(
                        "example:one", "a" * 64, deadline
                    ):
                        self.fail("accepted an expired response")
                self.assertFalse(resolved.is_set())
            finally:
                release.set()
            self.assertTrue(resolved.wait(2))

    def test_registry_connection_waits_for_the_deadline_but_30_s_at_most(self):
        address = (2, 1, 6, "", ("192.0.2.1", 443))
        for left, expected in ((100, 30), (5, 5)):
            connection = models._RegistryConnection(models.REGISTRY, left)
            clock = SimpleNamespace(monotonic=lambda: 0)
            with (
                self.subTest(left=left),
                patch.object(models, "time", clock),
                patch.object(
                    models, "_registry_addresses", return_value=[address]
                ),
                patch.object(models.socket, "socket") as opened,
            ):
                channel = connection._connect_tcp()
                self.assertIs(opened.return_value, channel)
                channel.settimeout.assert_called_once_with(expected)

    @staticmethod
    def connection(status, location=None):
        response = MagicMock(status=status)
        response.getheader.return_value = location
        conn = Mock()
        conn.getresponse.return_value = response
        return conn


class ModelStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "source"
        self.source.mkdir()
        self.dest = self.root / "copy"
        blob = b"tiny verified model"
        self.digest = hashlib.sha256(blob).hexdigest()
        self.blob = self.source / "blobs" / ("sha256-" + self.digest)
        self.blob.parent.mkdir()
        self.blob.write_bytes(blob)
        self.manifest = (
            self.source / "manifests/registry.ollama.ai/library/example/one"
        )
        self.manifest.parent.mkdir(parents=True)
        self.manifest.write_text(
            json.dumps(
                {
                    "config": {
                        "digest": "sha256:" + self.digest,
                        "size": len(blob),
                    },
                    "layers": [],
                }
            )
        )
        self.pins = {
            "example:one": hashlib.sha256(
                self.manifest.read_bytes()
            ).hexdigest()
        }
        self.patch = patch.object(models, "PINS", self.pins)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def test_exact_store_copy_and_full_verification(self):
        receipt = models.prepare(self.source, self.dest)
        self.assertEqual(models.verify(self.dest), receipt)
        self.assertEqual(len(receipt["files"]), 2)
        self.assertEqual(
            self.blob.read_bytes(),
            (self.dest / self.blob.relative_to(self.source)).read_bytes(),
        )
        self.assertEqual(
            (self.dest / models.RECEIPT).stat().st_mode & 0o777, 0o400
        )

    def test_existing_destination_is_not_overwritten(self):
        self.dest.mkdir()
        with self.assertRaises(ValueError):
            models.prepare(self.source, self.dest)
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_symlink_and_hardlink_sources_are_rejected(self):
        other = self.root / "other"
        self.blob.rename(other)
        self.blob.symlink_to(other)
        with self.assertRaises((ValueError, OSError)):
            models.prepare(self.source, self.dest)
        self.assertFalse((self.dest / models.RECEIPT).exists())
        self.blob.unlink()
        os.link(other, self.blob)
        with self.assertRaises(ValueError):
            models.checked_file(self.blob, self.digest)

    def test_a_file_that_disappears_during_the_check_is_missing(self):
        output = Mock(write=lambda _: self.blob.unlink(missing_ok=True))
        with self.assertRaises(FileNotFoundError):
            models.checked_file(self.blob, self.digest, output=output)

    def test_corrupt_source_never_gets_a_verified_receipt(self):
        self.blob.write_bytes(b"corrupt")
        with self.assertRaises(ValueError):
            models.prepare(self.source, self.dest)
        self.assertFalse((self.dest / models.RECEIPT).exists())

    def test_changed_manifest_is_rejected_before_creating_destination(self):
        self.manifest.write_text("{}")
        with self.assertRaises(ValueError):
            models.prepare(self.source, self.dest)
        self.assertFalse(self.dest.exists())

    def test_group_writable_artifact_is_rejected(self):
        self.blob.chmod(0o664)
        with self.assertRaises(ValueError):
            models.prepare(self.source, self.dest)
        self.assertFalse((self.dest / models.RECEIPT).exists())

    def test_corrupt_destination_or_extra_file_is_rejected(self):
        models.prepare(self.source, self.dest)
        extra = self.dest / "extra"
        extra.write_text("unexpected")
        with self.assertRaises(ValueError):
            models.verify(self.dest)
        extra.unlink()
        blob = self.dest / self.blob.relative_to(self.source)
        blob.chmod(0o600)
        blob.write_bytes(b"bad")
        with self.assertRaises(ValueError):
            models.verify(self.dest)

    def test_nonprivate_parent_and_symlink_ancestors_rejected(self):
        self.root.chmod(0o755)
        with self.assertRaises(ValueError):
            models.prepare(self.source, self.dest)
        self.root.chmod(0o700)
        alias = self.root / "alias"
        alias.symlink_to(self.source, target_is_directory=True)
        with self.assertRaises(ValueError):
            models.plan(alias)

    def test_copy_under_group_writable_umask_creates_every_private_parent(
        self,
    ):
        previous = os.umask(0o002)
        try:
            receipt = models.prepare(self.source, self.dest)
        finally:
            os.umask(previous)
        self.assertEqual(models.verify(self.dest), receipt)
        for directory, subdirectories, files in os.walk(self.dest):
            self.assertEqual(Path(directory).stat().st_mode & 0o777, 0o700)
            for name in subdirectories:
                self.assertEqual(
                    (Path(directory) / name).stat().st_mode & 0o777, 0o700
                )
            for name in files:
                self.assertEqual(
                    (Path(directory) / name).stat().st_mode & 0o777, 0o400
                )

    def test_existing_unsafe_or_symlink_parent_is_not_repaired_or_followed(
        self,
    ):
        create = models.model_source.create_private_root
        outside = self.root / "outside"
        outside.mkdir(mode=0o700)
        for case in ("group-writable", "symlink"):
            with self.subTest(case=case):
                destination = self.root / case

                @contextmanager
                def injected(parent, name):
                    with create(parent, name) as root:
                        intermediate = destination / "manifests"
                        if case == "group-writable":
                            intermediate.mkdir(mode=0o775)
                            intermediate.chmod(0o775)
                        else:
                            intermediate.symlink_to(
                                outside, target_is_directory=True
                            )
                        yield root

                checked = models.checked_file
                copied = []

                def counted(path, digest, size=None, output=None):
                    if output is not None and not isinstance(
                        output, io.BytesIO
                    ):
                        copied.append(path)
                    return checked(path, digest, size, output)

                with (
                    patch.object(
                        models.model_source,
                        "create_private_root",
                        injected,
                    ),
                    patch.object(models, "checked_file", side_effect=counted),
                    self.assertRaises((ValueError, OSError)),
                ):
                    models.prepare(self.source, destination)
                self.assertEqual(copied, [])
                self.assertFalse((destination / models.RECEIPT).exists())
                if case == "group-writable":
                    self.assertEqual(
                        (destination / "manifests").stat().st_mode & 0o777,
                        0o775,
                    )
                else:
                    self.assertTrue((destination / "manifests").is_symlink())
                self.assertEqual(list(outside.iterdir()), [])

    def test_verify_rejects_unsafe_existing_intermediate_without_chmod(self):
        models.prepare(self.source, self.dest)
        parent = self.dest / "manifests/registry.ollama.ai"
        parent.chmod(0o775)
        with self.assertRaises((ValueError, OSError)):
            models.verify(self.dest)
        self.assertEqual(parent.stat().st_mode & 0o777, 0o775)

    def test_verify_rejects_extra_empty_directory_or_symlink(self):
        models.prepare(self.source, self.dest)
        extra = self.dest / "extra"
        for kind in ("directory", "symlink"):
            with self.subTest(kind=kind):
                if kind == "directory":
                    extra.mkdir(mode=0o700)
                else:
                    extra.symlink_to(self.source, target_is_directory=True)
                with self.assertRaises(ValueError):
                    models.verify(self.dest)
                if kind == "directory":
                    extra.rmdir()
                else:
                    extra.unlink()

    def test_verify_rejects_link_fifo_or_oversize_receipt_without_blocking(
        self,
    ):
        models.prepare(self.source, self.dest)
        receipt = self.dest / models.RECEIPT
        saved = self.root / "saved-receipt"
        receipt.rename(saved)
        for kind in ("symlink", "hardlink", "fifo", "oversize"):
            with self.subTest(kind=kind):
                if kind == "symlink":
                    receipt.symlink_to(saved)
                elif kind == "hardlink":
                    os.link(saved, receipt)
                elif kind == "fifo":
                    os.mkfifo(receipt, 0o400)
                else:
                    receipt.write_bytes(b" " * (128 * 1024 + 1))
                    receipt.chmod(0o400)
                with self.assertRaises((ValueError, OSError)):
                    models.verify(self.dest)
                receipt.unlink()

    def test_destination_parent_replacement_during_copy_is_rejected(self):
        parent = self.root / "publish"
        parent.mkdir(mode=0o700)
        destination = parent / "copy"
        checked = models.checked_file
        replaced = False

        def replace_parent(path, digest, size=None, output=None):
            nonlocal replaced
            if (
                output is not None
                and not isinstance(output, io.BytesIO)
                and not replaced
            ):
                replaced = True
                parent.rename(self.root / "publish-saved")
                parent.mkdir(mode=0o700)
            return checked(path, digest, size, output)

        with (
            patch.object(models, "checked_file", side_effect=replace_parent),
            self.assertRaisesRegex(ValueError, "directory_changed"),
        ):
            models.prepare(self.source, destination)
        self.assertEqual(list(parent.iterdir()), [])
        self.assertFalse(
            (self.root / "publish-saved/copy" / models.RECEIPT).exists()
        )

    def test_existing_artifact_is_never_overwritten(self):
        create = models.model_source.create_private_root
        sentinel = b"do not overwrite"

        @contextmanager
        def injected(parent, name):
            with create(parent, name) as root:
                parent_fd, leaf = root.relative_parent(
                    "blobs/sha256-" + self.digest, private=True, create=True
                )
                fd = os.open(
                    leaf,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                    0o400,
                    dir_fd=parent_fd,
                )
                with os.fdopen(fd, "wb") as stream:
                    stream.write(sentinel)
                yield root

        with (
            patch.object(models.model_source, "create_private_root", injected),
            self.assertRaises(FileExistsError),
        ):
            models.prepare(self.source, self.dest)
        self.assertEqual(
            (self.dest / "blobs" / self.blob.name).read_bytes(), sentinel
        )
        self.assertFalse((self.dest / models.RECEIPT).exists())

    def test_receipt_leaf_replacement_before_success_is_rejected(self):
        fsync = os.fsync
        receipt = self.dest / models.RECEIPT
        replaced = False

        def replace_receipt(fd):
            nonlocal replaced
            if receipt.exists() and not replaced:
                opened = os.fstat(fd)
                named = receipt.stat()
                if (opened.st_dev, opened.st_ino) == (
                    named.st_dev,
                    named.st_ino,
                ):
                    replaced = True
                    receipt.rename(self.root / "original-receipt")
                    receipt.write_bytes(b"{}\n")
                    receipt.chmod(0o400)
            return fsync(fd)

        with (
            patch.object(models.os, "fsync", side_effect=replace_receipt),
            self.assertRaisesRegex(ValueError, "receipt changed"),
        ):
            models.prepare(self.source, self.dest)
        self.assertTrue(replaced)
        with self.assertRaises(ValueError):
            models.verify(self.dest)

    def test_verify_detects_named_artifact_replacement_during_hashing(self):
        models.prepare(self.source, self.dest)
        artifact = self.dest / "blobs" / self.blob.name
        saved = self.root / "saved-artifact"
        for content in (self.blob.read_bytes(), b"wrong replacement bytes"):
            with self.subTest(same_bytes=content == self.blob.read_bytes()):
                identity = artifact.stat()
                fstat = os.fstat
                reads = 0

                def replace_on_final_fstat(fd):
                    nonlocal reads
                    info = fstat(fd)
                    if (info.st_dev, info.st_ino) == (
                        identity.st_dev,
                        identity.st_ino,
                    ):
                        reads += 1
                        if reads == 2:
                            artifact.rename(saved)
                            artifact.write_bytes(content)
                            artifact.chmod(0o400)
                    return info

                with (
                    patch.object(
                        models.os, "fstat", side_effect=replace_on_final_fstat
                    ),
                    self.assertRaisesRegex(ValueError, "source changed"),
                ):
                    models.verify(self.dest)
                self.assertEqual(reads, 2)
                artifact.unlink()
                saved.rename(artifact)

    def test_verify_rechecks_receipt_after_artifact_hashing(self):
        for mutation in ("changed-bytes", "same-bytes-replacement"):
            with self.subTest(mutation=mutation):
                destination = self.root / mutation
                models.prepare(self.source, destination)
                receipt = destination / models.RECEIPT
                checked = models.checked_file
                changed = False

                def replace_after_hash(path, digest, size=None, output=None):
                    nonlocal changed
                    count = checked(path, digest, size, output)
                    if (
                        path == destination / "blobs" / self.blob.name
                        and not changed
                    ):
                        changed = True
                        original = receipt.read_bytes()
                        if mutation == "same-bytes-replacement":
                            receipt.rename(self.root / ("saved-" + mutation))
                            receipt.write_bytes(original)
                        else:
                            receipt.chmod(0o600)
                            receipt.write_bytes(b"{}\n")
                        receipt.chmod(0o400)
                    return count

                with (
                    patch.object(
                        models, "checked_file", side_effect=replace_after_hash
                    ),
                    self.assertRaisesRegex(ValueError, "receipt changed"),
                ):
                    models.verify(destination)
                self.assertTrue(changed)

    def test_verify_rechecks_inventory_after_artifact_hashing(self):
        for extra_kind in ("empty-directory", "file"):
            with self.subTest(extra_kind=extra_kind):
                destination = self.root / extra_kind
                models.prepare(self.source, destination)
                checked = models.checked_file
                changed = False

                def add_after_hash(path, digest, size=None, output=None):
                    nonlocal changed
                    count = checked(path, digest, size, output)
                    if (
                        path == destination / "blobs" / self.blob.name
                        and not changed
                    ):
                        changed = True
                        extra = destination / "manifests/extra"
                        if extra_kind == "empty-directory":
                            extra.mkdir(mode=0o700)
                        else:
                            extra.write_bytes(b"unexpected")
                            extra.chmod(0o400)
                    return count

                with (
                    patch.object(
                        models, "checked_file", side_effect=add_after_hash
                    ),
                    self.assertRaisesRegex(
                        ValueError, "unexpected model-store"
                    ),
                ):
                    models.verify(destination)
                self.assertTrue(changed)

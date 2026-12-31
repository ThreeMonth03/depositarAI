"""The download of a model: continue, check, and publish each file once."""

import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import ANY, Mock, patch

from depositarai.operations.models import cli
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

    def test_embedding_needs_a_local_source_before_import(self):
        command = [
            "prepare-search-models",
            "fetch",
            "--model-set",
            "embedding",
            "--destination",
            str(self.stage),
        ]
        with (
            patch.object(sys, "argv", command),
            patch.object(cli, "import_embedding") as load,
            redirect_stderr(io.StringIO()) as error,
            self.assertRaises(SystemExit) as stopped,
        ):
            cli.main()
        self.assertEqual(2, stopped.exception.code)
        self.assertIn("--source", error.getvalue())
        load.assert_not_called()

    def test_a_wrong_path_gets_one_line_with_its_option(self):
        good, empty = str(self.stage), self.root / "empty"
        empty.mkdir(mode=0o700)
        lines = str(self.root / "two\nlines")
        for option, words in (
            ("--destination", ["verify", "--destination", lines]),
            ("--destination", ["verify", "--destination", str(empty)]),
            ("--source", ["copy", "--source", lines, "--destination", "/a"]),
            ("--source", ["copy", "--source", "one", "--destination", "two"]),
            # This folder is there, but it has no models.
            ("--source", ["copy", "--source", good, "--destination", lines]),
            (
                "--destination",
                ["copy", "--source", good, "--destination", lines + "/a"],
            ),
            (
                "--destination",
                ["copy", "--source", good, "--destination", "a"],
            ),
        ):
            with (
                patch.object(sys, "argv", ["prepare-search-models", *words]),
                redirect_stderr(io.StringIO()) as error,
                self.assertRaises(SystemExit) as stopped,
            ):
                cli.main()
            self.assertEqual(1, stopped.exception.code)
            [line] = error.getvalue().splitlines()
            self.assertTrue(line.startswith(f"{words[0]} failed: "), line)
            named = [
                name for name in ("--source", "--destination") if name in line
            ]
            self.assertEqual([option], named, line)
            self.assertNotIn("Errno", line)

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
        names = [self.model]
        opener = Mock(
            side_effect=[
                blob_response(BlobResponse(self.config)),
                KeyboardInterrupt,
                blob_response(BlobResponse(self.weights)),
            ]
        )
        with patch.object(models, "ANSWER_MODEL", self.model):
            with self.assertRaises(KeyboardInterrupt):
                models.fetch(self.stage, open_blob=opener, names=names)
            self.assertFalse((self.stage / "manifests").exists())
            result = models.fetch(self.stage, open_blob=opener, names=names)
            self.assertEqual(
                result["models"], {self.model: self.pins[self.model]}
            )
            self.assertEqual(opener.call_count, 3)
            self.blob_path(self.weights).chmod(0o600)
            self.blob_path(self.weights).write_bytes(b"x" * len(self.weights))
            with self.assertRaisesRegex(ValueError, "digest mismatch"):
                models.fetch(self.stage, open_blob=opener, names=names)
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
            # An installation downloads the weights to their final place.
            weights = self.blob_path(self.weights)
            before = weights.stat()
            again = models.fetch(
                self.stage, source=weights, open_blob=opener, names=[scope]
            )

        self.assertEqual(again, staged)
        self.assertEqual(weights.stat().st_ino, before.st_ino)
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

    def test_r07_has_weights_and_a_manifest_of_its_own(self):
        trained, params = b"weights after our training", b'{"num_ctx":2048}'
        model_pins = self.manifests / self.model.split(":")[0]
        expected = self.write_manifest(
            model_pins.name + ":270m-q8-r07", self.config, trained, params
        )
        (model_pins / "config.json").write_bytes(self.config)
        (model_pins / "params.json").write_bytes(params)
        source = self.root / "r07.gguf"
        command = ["prepare-search-models", "fetch"]
        command += ["--model-set", "embedding-r07", "--source", str(source)]
        command += ["--destination", str(self.stage)]
        pins = {
            "MODEL": self.model,
            "R07_MODEL_DIGEST": expected,
            "R07_WEIGHTS_DIGEST": self.digest(trained),
        }
        output, error = io.StringIO(), io.StringIO()
        with (
            patch.multiple(models.embedding, **pins),
            patch.object(sys, "argv", command),
            redirect_stdout(output),
            redirect_stderr(error),
        ):
            with self.assertRaises(SystemExit):
                cli.main()
            self.assertEqual(
                "fetch failed: No such file or directory: "
                f"{str(source)!r}. Check --source.\n",
                error.getvalue(),
            )
            source.touch(0o600)
            source.write_bytes(b"!" + trained[1:])
            with self.assertRaises(SystemExit):
                cli.main()
            self.assertIn("digest mismatch", error.getvalue())
            self.assertFalse((self.stage / "manifests").exists())
            source.write_bytes(trained)
            cli.main()
        report = json.loads(output.getvalue().splitlines()[-1])
        self.assertEqual({self.model: expected}, report["models"])
        for path in models.embedding_manifest_paths(self.model):
            written = (self.stage / path).read_bytes()
            self.assertEqual(expected, self.digest(written))
        self.assertEqual(trained, self.blob_path(trained).read_bytes())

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

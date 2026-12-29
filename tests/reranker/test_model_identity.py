"""Verify the pinned model files and loader settings."""

import hashlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from depositarai.reranker import model


class ModelIdentityTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.artifacts = {
            name: ("reviewed fixture: " + name).encode()
            for name in model.MODEL_HASHES
        }
        for name, content in self.artifacts.items():
            (self.directory / name).write_bytes(content)
        hashes = {
            name: hashlib.sha256(content).hexdigest()
            for name, content in self.artifacts.items()
        }
        pins = patch.object(model, "MODEL_HASHES", hashes)
        pins.start()
        self.addCleanup(pins.stop)
        dependencies = patch.dict(
            "sys.modules", {"torch": None, "transformers": None}
        )
        dependencies.start()
        self.addCleanup(dependencies.stop)

    def test_complete_artifact_inventory_verifies(self):
        model.verify_model(self.directory)
        for name, content in self.artifacts.items():
            path = self.directory / name
            with self.subTest(name=name):
                path.write_bytes(content + b"changed")
                try:
                    with self.assertRaisesRegex(ValueError, "identity"):
                        model.verify_model(self.directory)
                finally:
                    path.write_bytes(content)

    def test_verified_snapshot_uses_local_bpe_and_eager_fp16(self):
        torch = SimpleNamespace(
            cuda=SimpleNamespace(
                is_available=lambda: True, device_count=lambda: 1
            ),
            float16=object(),
            float32=object(),
            set_num_threads=Mock(),
            set_num_interop_threads=Mock(),
            inference_mode=Mock(),
        )
        load_tokenizer, load_model = Mock(), Mock()
        transformers = SimpleNamespace(
            TokenizersBackend=SimpleNamespace(from_pretrained=load_tokenizer),
            AutoModelForSequenceClassification=SimpleNamespace(
                from_pretrained=load_model
            ),
        )
        cuda_model = load_model.return_value.eval.return_value.to.return_value
        cuda_model.parameters.return_value = []
        with (
            patch.dict("sys.modules", torch=torch, transformers=transformers),
            patch.object(model.Ranker, "rank"),
        ):
            model.Ranker(self.directory)

        load_tokenizer.assert_called_once_with(
            self.directory, local_files_only=True
        )
        load_model.assert_called_once_with(
            self.directory,
            local_files_only=True,
            trust_remote_code=True,
            dtype=torch.float16,
            attn_implementation="eager",
            use_safetensors=True,
        )

    def test_incomplete_gpu_dependencies_fail_before_loading_the_model(self):
        with (
            patch.dict(
                "sys.modules",
                torch=SimpleNamespace(),
                transformers=SimpleNamespace(),
            ),
            self.assertRaisesRegex(TypeError, "incompatible reranker"),
        ):
            model.Ranker(self.directory)

    def test_modified_artifact_is_rejected_before_model_loading(self):
        for name, content in self.artifacts.items():
            with self.subTest(artifact=name):
                path = self.directory / name
                path.write_bytes(content + b"tampered")
                try:
                    with self.assertRaisesRegex(
                        ValueError, "model identity mismatch"
                    ):
                        model.Ranker(self.directory)
                finally:
                    path.write_bytes(content)

    def test_missing_artifact_is_rejected_before_model_loading(self):
        for name, content in self.artifacts.items():
            with self.subTest(artifact=name):
                path = self.directory / name
                path.unlink()
                try:
                    with self.assertRaises(FileNotFoundError):
                        model.Ranker(self.directory)
                finally:
                    path.write_bytes(content)

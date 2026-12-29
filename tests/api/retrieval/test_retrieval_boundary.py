"""Check the operations and settings accepted by the retrieval worker."""

import dataclasses
import unittest
from pathlib import Path
from unittest.mock import patch

from depositarai.api.retrieval.retrieval_backend import RetrievalBackend
from depositarai.api.retrieval.schemas import RetrievalRequest
from depositarai.api.shared.backend import LocalBackend
from depositarai.api.shared.config import Settings
from tests.support.dataset_fixtures import IDS, browse_bundle


class RetrievalBoundaryTests(unittest.TestCase):
    def test_settings_reject_invalid_reranker_configuration(self):
        settings = Settings("a" * 40, "b" * 64, Path("/catalog"), Path("/key"))
        for changes in (
            {"rerank_enabled": "1"},
            {"rerank_candidates": 21},
            {"rerank_candidates": True},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                dataclasses.replace(settings, **changes)

    def test_internal_request_has_no_model_mode_or_spatial_override(self):
        for extra in (
            {"mode": "semantic"},
            {"model": "arbitrary"},
            {"top_k": True},
            {"conditions": {"place": "七股"}},
            {"conditions": {"bbox": [1, 1, 2, 2]}},
            {"conditions": {"time": {"start": "2025", "end": "2024"}}},
            {"query_zh": ""},
            {"query_zh": "珊瑚\u200b礁"},
            {"query_zh": "x" * 513},
            {"query_en": "climate"},
            {"query_en": [""]},
            {"query_en": ["climate\u200b"]},
            {"query_en": ["x" * 513]},
            {"query_en": ["a", "b", "c", "d"]},
            {"query_en": [None]},
        ):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                RetrievalRequest(query="氣候", **extra)

    def test_worker_allowlist_contains_only_current_operations(self):
        self.assertEqual(
            LocalBackend.operations,
            {"scope", "retrieve", "rerank", "ready"},
        )
        self.assertEqual(
            RetrievalBackend.operations,
            LocalBackend.operations
            | {"condition_states", "filter_suggestions"},
        )
        settings = Settings("a" * 40, "b" * 64, Path("/catalog"), Path("/key"))
        worker = RetrievalBackend(settings=settings)
        for operation, payload in (
            ("plan", {}),
            ("answer", {}),
            ("shell", {}),
            ("retrieve_filtered", {}),
            ("condition_states", {"ids": [], "conditions": {}}),
            (
                "condition_states",
                {"ids": [f"x{i}" for i in range(41)], "conditions": {}},
            ),
            ("condition_states", {"ids": ["x", "x"], "conditions": {}}),
            (
                "condition_states",
                {"ids": ["x"], "conditions": {"bbox": [1, 1, 2, 2]}},
            ),
        ):
            with (
                self.subTest(operation=operation),
                self.assertRaises(ValueError),
            ):
                worker.dispatch(operation, payload)


def test_the_worker_checks_an_area_by_its_members():
    module = "depositarai.api.retrieval.retrieval_backend."
    with (
        patch(module + "sealed_bundle", return_value=browse_bundle()),
        patch(module + "index.area_members", return_value={IDS[1]}),
    ):
        settings = Settings("a" * 40, "b" * 64, Path("/catalog"), Path("/key"))
        reply = RetrievalBackend(settings=settings).dispatch(
            "condition_states",
            {"ids": IDS[:3], "conditions": {"place": "region:北部"}},
        )
    assert reply["states"] == dict(
        zip(IDS[:3], ("outside", "match", "outside"))
    )

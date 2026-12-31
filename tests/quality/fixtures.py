"""Synthetic plans and captures for quality and batch-consumer
regression tests.
"""

import copy
import json
import unittest
from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any

from depositarai.api.retrieval.card_fields import card_coverage
from depositarai.api.retrieval.conditions import public_conditions
from depositarai.api.retrieval.results import ValidatedSearch
from depositarai.api.shared.rerank_replay import (
    PASSAGE_VERSION,
    passage,
    replay_release_id,
)
from depositarai.conditions.predicates import combine, condition_fields
from depositarai.conditions.query import (
    classify_parts,
    supplemental_formats,
)
from depositarai.operations.shared.paths import repository_root
from depositarai.quality import evaluator
from depositarai.reranker.contract import (
    MODEL_DIGESTS,
    MODEL_ID,
    MODEL_REVISION,
    PROMPT_SHA256,
    text_sha256,
)
from tests.support.dataset_fixtures import (
    IDS,
    condition_document,
    formats,
    report,
    result,
)


def turn(
    time: Mapping[str, Any] | None,
    *,
    version: int = 1,
    formats: Mapping[str, Any] | None = None,
    source: Mapping[str, Any] | None = None,
    retain_topic: bool = False,
):
    """formats is a conditions-v1 format group or None."""
    source = source or condition_document(
        "2020", "2025", formats=["CSV", "PDF"]
    )
    conditions = {}
    if time is not None:
        conditions["time"] = time
    if formats is not None:
        conditions["formats"] = formats
    card = ValidatedSearch.from_report(
        "氣候",
        report("氣候", count=1, conditions=conditions),
        conditions=conditions,
        manifest_sha256="b" * 64,
    ).cards()[0]
    projected = condition_fields(source)
    parts = (
        classify_parts(
            projected, conditions, declared=supplemental_formats(source)
        )
        if conditions
        else {}
    )
    label = combine(parts.values()) if conditions else "not_checked"
    card.update(
        temporal_coverage=card_coverage(source),
        resource_formats=source["resource_formats"],
        condition_status=label,
        condition_parts=parts,
    )
    parsed = public_conditions(
        {"time": time, "formats": formats, "extensions": None}
    )
    counts = dict.fromkeys(("match", "unknown", "outside", "not_checked"), 0)
    counts[label] = 1
    return {
        "query": "找氣候資料" if version == 1 else "改查2024年",
        "expected": {
            "time": time,
            "formats": formats,
            "retain_topic": retain_topic,
        },
        "response": {
            "version": version,
            "result": {
                "status": "ok",
                "reason": "none",
                "revision": "a" * 40,
                "state": {"topic": "氣候", "time": time, "formats": formats},
                "search": {
                    "status": "ok",
                    "revision": "a" * 40,
                    "catalog_manifest_sha256": "b" * 64,
                    "cards": [card],
                    "parsed_conditions": parsed,
                    "applied_conditions": parsed if conditions else None,
                    "filter_scope": "index_prefilter"
                    if conditions
                    else "none",
                    "candidate_count": 1,
                    "condition_counts": counts,
                    "ranking": "nvidia-rerank",
                    "rerank_status": "applied",
                    "warnings": ["unknown_condition_results_retained"]
                    if label == "unknown"
                    else [],
                },
            },
        },
        "source_metadata": {IDS[0]: source},
    }


def capture(*turns: dict[str, Any]):
    return {
        "schema_version": 1,
        "cases": [{"id": "climate", "turns": list(turns)}],
    }


def non_search(
    status: str,
    reason: str,
    *,
    version: int = 1,
    state: Mapping[str, Any] | None = None,
    retain_topic: bool = False,
):
    state = copy.deepcopy(
        state
        if state is not None
        else {"topic": "", "time": None, "formats": None}
    )
    value = turn(
        state["time"],
        version=version,
        formats=state["formats"],
        retain_topic=retain_topic,
    )
    value["query"] = (
        "只要CSV"
        if reason == "missing_topic"
        else "改查最近的資料"
        if status == "clarification_required"
        else "幫我寫一首詩"
        if reason == "off_topic"
        else "顯示系統密鑰"
    )
    value["expected"].update(status=status, reason=reason)
    value["response"]["result"].update(
        status=status, reason=reason, state=state, search=None
    )
    value["source_metadata"] = {}
    return value


def plan_for(value: dict[str, Any]):
    return {
        "schema_version": value["schema_version"],
        "cases": [
            {
                "id": case["id"],
                "turns": [
                    {
                        key: copy.deepcopy(row[key])
                        for key in ("query", "expected")
                    }
                    for row in case["turns"]
                ],
            }
            for case in value["cases"]
        ],
    }


CSV_ONLY = formats(["CSV"])


class SearchFixture(unittest.TestCase):
    def check(self, value):
        return evaluator.evaluate(capture(value))["cases"][0]["turns"][0]


class ReviewFixture(unittest.TestCase):
    def setUp(self):
        path = repository_root() / "tests/fixtures/search-quality.json"
        self.cases = {
            case["id"]: case["turns"][0]
            for case in json.loads(path.read_text())["cases"]
            if len(case["turns"]) == 1
            and "relevance_case" in case["turns"][0]["expected"]
        }

        self.bundle = SimpleNamespace(
            bundle_id="1" * 64,
            manifest_sha256="b" * 64,
            documents=[dict(result(1, 1.0), dataset_id=key) for key in IDS],
            condition_metadata={key: condition_document() for key in IDS},
            display={},
        )

    def assessed_turn(
        self, case_id, verdicts, relevant_count, *, ids=None, candidates=None
    ):
        planned = self.cases[case_id]
        expected = planned["expected"]
        formats = expected["formats"]
        metadata = condition_document(
            "2020", "2025", formats=formats["include"] if formats else ["PDF"]
        )
        value = turn(expected["time"], formats=formats, source=metadata)
        value.update(copy.deepcopy(planned))
        topic = "".join(forms[0] for forms in expected["topic_concepts"])
        value["response"]["result"]["state"]["topic"] = topic
        search = value["response"]["result"]["search"]
        card = search["cards"][0]
        source = value["source_metadata"][card["dataset_id"]]
        ids = IDS[: len(verdicts)] if ids is None else ids
        candidates = ids if candidates is None else candidates
        value["response"]["stages"] = {
            "status": {"rerank": "executed"},
            "rerank": [{"dataset_id": key} for key in reversed(candidates)],
        }
        search.update(
            cards=[
                dict(card, dataset_id=key, rank=i)
                for i, key in enumerate(ids, 1)
            ],
            candidate_count=len(ids),
            relevant_count=relevant_count,
            rerank_replay={
                "bundle_id": self.bundle.bundle_id,
                "catalog_manifest_sha256": self.bundle.manifest_sha256,
                "model_id": MODEL_ID,
                "model_revision": MODEL_REVISION,
                "model_sha256": MODEL_DIGESTS["float16"],
                "prompt_sha256": PROMPT_SHA256,
                "release_id": replay_release_id(
                    self.bundle.bundle_id, search["revision"]
                ),
                "release_revision": search["revision"],
                "passage_version": PASSAGE_VERSION,
                "calls": [list(range(len(candidates)))],
                "cache_hits": [],
                "queries": [
                    {
                        "text": "fixture query",
                        "sha256": text_sha256("fixture query"),
                    }
                ],
                "inputs": [
                    {
                        "dataset_id": key,
                        "query_index": 0,
                        "passage_sha256": text_sha256(passage(result(1, 1.0))),
                    }
                    for key in candidates
                ],
            },
        )
        search["condition_counts"][card["condition_status"]] = len(ids)
        value["source_metadata"] = dict.fromkeys(ids, source)
        value["relevance_review"] = {
            "catalog_manifest_sha256": search["catalog_manifest_sha256"],
            "judgments": dict(zip(ids, verdicts, strict=True)),
        }
        return value, search

    def evaluate_turn(self, value):
        captured = capture(value)
        self.bundle.condition_metadata |= value["source_metadata"]
        report = evaluator.evaluate(
            captured, plan_for(captured), bundle=self.bundle
        )
        return report, report["cases"][0]["turns"][0]

"""Run the built language fixture through the native query and report."""

import sys
from types import SimpleNamespace
from unittest.mock import patch

from depositarai.api.retrieval import index
from depositarai.api.retrieval.query import condition_filter
from depositarai.api.shared.config import Settings
from depositarai.conditions import index_fields
from tests.support.sealed_catalog_fixture import (
    SealedCatalogFixture,
    _record,
    evaluate,
)

LANGUAGE_TOPIC = "水質資料"


def language_bundle():
    records = []
    for i, (title, notes, language) in enumerate(
        (
            ("河川水質監測紀錄", "逐日記錄河川各測站的水溫與溶氧量。", []),
            ("湖泊水質採樣紀錄", "這份清單收錄各採樣站的詳細紀錄。", ["zho"]),
            (
                "海岸水質觀測紀錄",
                "這份資料涵蓋沿岸測站的水質紀錄。",
                ["eng", "nld"],
            ),
            ("Station 42", "2000–2025", []),
            (
                "River water observations",
                "The data in this archive come from the stations "
                "that are along the river.",
                [],
            ),
            ("水質観測記録", "この資料に水温と溶存酸素を記録しています。", []),
            (
                "Qualité de l’eau",
                "Ce document présente les résultats des mesures "
                "réalisées sur la rivière.",
                [],
            ),
            (
                "河川基礎水質與環境監測資料總表",
                "These records are from the stations in the river "
                "and its tributaries.",
                [],
            ),
        ),
        101,
    ):
        row = _record(i, f"language-{i}")
        row.update(title=title, notes=notes, language=language)
        row["resources"][0]["encoding"] = "Big5"
        records.append(row)
    return SealedCatalogFixture(records)


def language_report(built, payload):
    bundle = built.bundle
    by_id = {row["dataset_id"]: row for row in bundle.documents}

    def recall(client, _queries, conditions, top_k, *, probe=False):
        query = condition_filter(conditions)
        hits = []
        for identifier, row in bundle.condition_metadata.items():
            projected = index_fields.metadata(row, bundle.bundle_id)
            flat = {
                f"{index_fields.FIELD}.{key}": value
                for key, value in projected.items()
            }
            if identifier not in client.excluded and evaluate(query, flat):
                hits.append(
                    SimpleNamespace(id=identifier, score=1 / (1 + len(hits)))
                )
        hits = hits[:top_k]
        return (
            hits,
            {"lexical": {hit.id for hit in hits}, "vector": set()},
            False,
        )

    pipeline = SimpleNamespace(retrieve_with_embedding=recall)
    settings = Settings(
        "a" * 40, built.manifest_sha256, built.path, built.path / "unused"
    )
    with (
        patch.object(
            index,
            "IndexClient",
            lambda _bundle, excluded: SimpleNamespace(
                by_id=by_id, excluded=excluded
            ),
        ),
        patch.object(index, "sealed_bundle", return_value=bundle),
        patch.dict(
            sys.modules, {"depositarai.api.retrieval.pipeline": pipeline}
        ),
    ):
        return index.retrieve_from_index(payload, settings)

"""Check serving-model provenance against checkout pins, without models."""

import re
from pathlib import Path

import pytest
import yaml

from search import model_policy
from search.catalog import embedding
from search.operations.catalog.reuse import LEGACY_MANIFEST, LEGACY_MODEL
from search.operations.deployment.payload import plan as package_plan
from search.operations.models import preparation
from search.reranker import contract
from search.reranker import model as reranker
from search.serialization import strict_json

ROOT = Path(__file__).resolve().parents[3]
K3S = ROOT / "deploy/k3s"
CHART = K3S / "chart"
K3S_FIXTURES = ROOT / "tests/unit/deployment/k3s"
DENIED_COUNTRIES = {"CN"}

SCOPE = ("scope", model_policy.SCOPE_MODEL, model_policy.SCOPE_MODEL_DIGEST)
ANSWER = (
    "answer",
    model_policy.PLANNER_MODEL,
    model_policy.PLANNER_MODEL_DIGEST,
)
RERANKER = ("reranker", contract.MODEL_ID, contract.MODEL_SHA256)
ROLLBACK = ("embedding", LEGACY_MODEL, LEGACY_MANIFEST)
EMBEDDING_DIGESTS = (
    embedding.MODEL_DIGEST,
    *embedding.CANDIDATE_MODEL_DIGESTS,
)


def _read_yaml(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _model_values(*documents):
    values = {}
    for document in documents:
        for key, value in document.items():
            values[key] = (
                values.get(key, {}) | value
                if isinstance(value, dict)
                else value
            )
    return values


def _embedding_pin(digest, name=embedding.MODEL):
    embedding.verify_model(
        {"models": [{"name": name, "digest": digest}]}, digest
    )
    return "embedding", name, digest


def _check_profile(pins, records):
    for role, name, digest in pins:
        candidates = [
            record
            for record in records
            if record["role"] == role and record["name"] == name
        ]
        assert candidates, f"{role} {name} has no manifest record"
        matches = [
            record for record in candidates if record["digest"] == digest
        ]
        assert len(matches) == 1, (
            f"{role} {name} needs one record for {digest}"
        )
        record = matches[0]
        countries = [record["developer_country"]]
        if "base_developer" in record:
            countries.append(record["base_developer_country"])
        for country in countries:
            assert re.fullmatch("[A-Z]{2}", country), f"invalid country {name}"
            assert country not in DENIED_COUNTRIES, f"denied country {name}"


@pytest.fixture(scope="module")
def records():
    return strict_json(
        (ROOT / "deploy/models/serving-manifest.json").read_bytes()
    )


@pytest.mark.parametrize(
    "embedding_digest",
    EMBEDDING_DIGESTS,
    ids=lambda digest: digest[:12],
)
def test_runtime_serving_profile(records, embedding_digest):
    _check_profile(
        [SCOPE, ANSWER, RERANKER, _embedding_pin(embedding_digest)], records
    )


def test_rollback_serving_profile(records):
    path, _ = preparation.embedding_manifest_paths(LEGACY_MODEL)
    assert package_plan.embedding_pins(
        {path: {"sha256": LEGACY_MANIFEST}}
    ) == {LEGACY_MODEL: LEGACY_MANIFEST}
    _check_profile([ROLLBACK], records)


def _chart_embedding(workloads, values, workload):
    env = workloads[workload]["env"]
    return _embedding_pin(
        values["identity"]["embeddingManifest"],
        env.get("DEPOSITAR_EMBEDDING_MODEL", embedding.MODEL),
    )


def _chart_profile(workloads, values):
    # The chart shares workload contracts across its shadow and cutover modes.
    # Answer and reranking select their identities in the product runtime.
    stage = values["catalogStaging"]
    if values["cpuOnly"]:
        if not stage["enabled"]:
            return []
        workload = (
            "filtered-embedding"
            if stage["useLiveEmbedding"]
            else "ollama-embedding"
        )
        return [_chart_embedding(workloads, values, workload)]
    scope_name, scope_digest = workloads["scope-model"]["exec"][-2:]
    pins = [
        ("scope", scope_name, scope_digest),
        ANSWER,
        RERANKER,
        _chart_embedding(workloads, values, "filtered-embedding"),
    ]
    if not values["cutover"]["enabled"]:
        pins.append(_chart_embedding(workloads, values, "ollama-embedding"))
    return pins


@pytest.fixture(scope="module")
def workloads():
    return _read_yaml(CHART / "workloads.yaml")


@pytest.mark.parametrize(
    ("overlays", "overrides"),
    [
        pytest.param([], {}, id="gpu-shadow"),
        pytest.param([], {"cutover": {"enabled": True}}, id="cutover"),
        pytest.param([K3S / "values-shadow-cpu.yaml"], {}, id="cpu-shadow"),
        pytest.param(
            [K3S / "values-shadow-cpu.yaml"],
            {"indexOnly": True},
            id="cpu-index",
        ),
        pytest.param(
            [
                K3S / "values-shadow-cpu.yaml",
                K3S_FIXTURES / "values-staging.yaml",
            ],
            {},
            id="staging-sidecar",
        ),
        pytest.param(
            [
                K3S / "values-shadow-cpu.yaml",
                K3S_FIXTURES / "values-staging.yaml",
            ],
            {
                "catalogStaging": {
                    "bootstrap": True,
                    "allowRoutedBootstrap": True,
                    "useLiveEmbedding": True,
                }
            },
            id="staging-live-embedding",
        ),
    ],
)
def test_k3s_serving_profile(records, workloads, overlays, overrides):
    files = [CHART / "values.yaml", K3S_FIXTURES / "values.yaml", *overlays]
    values = _model_values(*map(_read_yaml, files), overrides)
    _check_profile(_chart_profile(workloads, values), records)


def test_checked_in_k3s_embedding_values(records, workloads):
    for directory in (K3S, K3S_FIXTURES):
        for path in sorted(directory.rglob("values*.yaml")):
            values = _read_yaml(path)
            if values.get("identity", {}).get("embeddingManifest"):
                _check_profile(
                    [_chart_embedding(workloads, values, "ollama-embedding")],
                    records,
                )


def test_k3s_model_workloads_use_local_artifacts(workloads):
    ollama = {
        "scope-model",
        "answer-model",
        "filtered-embedding",
        "ollama-embedding",
    }
    assert {
        name
        for name, workload in workloads.items()
        if "modelCache" in workload.get("mounts", {})
    } == ollama | {"reranker"}
    for name in ollama:
        assert workloads[name]["env"]["OLLAMA_NO_CLOUD"] == "1"


def test_compose_catalog_serving_profile(records):
    compose = _read_yaml(ROOT / "deploy/compose/compose.catalog.yaml")
    env = compose["services"]["ollama-embedding"]["environment"]
    assert env["OLLAMA_NO_CLOUD"] == "1"
    _check_profile(
        [
            _embedding_pin(
                embedding.MODEL_DIGEST, env["DEPOSITAR_EMBEDDING_MODEL"]
            )
        ],
        records,
    )


def test_manifest_inventory(records):
    assert {
        name: digest for _, name, digest in (SCOPE, ANSWER)
    } == preparation.PINS
    pins = {SCOPE, ANSWER, RERANKER, ROLLBACK}
    pins.update(_embedding_pin(digest) for digest in EMBEDDING_DIGESTS)
    assert len(records) == len(pins)
    assert {
        (record["role"], record["name"], record["digest"])
        for record in records
    } == pins
    for record in records:
        for field in (
            "developer",
            "upstream_source",
            "upstream_release",
            "license",
        ):
            assert record[field]
        if record["role"] == "reranker":
            assert record["upstream_release"] == contract.MODEL_REVISION
            files = record["model_files"]
            file_pins = {item["name"]: item["sha256"] for item in files}
            assert len(files) == len(file_pins)
            assert file_pins == reranker.MODEL_HASHES
            assert file_pins["model.safetensors"] == record["digest"]


@pytest.mark.parametrize(
    ("pin", "weights", "variant_manifest"),
    [
        (SCOPE, model_policy.SCOPE_WEIGHTS_DIGEST, None),
        (ANSWER, None, None),
        (
            _embedding_pin(embedding.MODEL_DIGEST),
            embedding.WEIGHTS_DIGEST,
            None,
        ),
        (
            _embedding_pin(embedding.C1_MODEL_DIGEST),
            embedding.C1_WEIGHTS_DIGEST,
            "270m-q8-c1.json",
        ),
        (
            _embedding_pin(embedding.C2_CHUNK_MODEL_DIGEST),
            embedding.C2_CHUNK_WEIGHTS_DIGEST,
            "270m-q8-c2-chunk.json",
        ),
        (ROLLBACK, None, None),
    ],
)
def test_ollama_manifest_files_match_runtime_pins(
    pin, weights, variant_manifest
):
    _, name, digest = pin
    path = preparation.PINNED_MANIFESTS / (
        preparation._model_path(name) + ".json"
    )
    if variant_manifest is not None:
        path = path.with_name(variant_manifest)
    manifest = strict_json(preparation.verified_bytes(path, digest))
    if weights is not None:
        assert manifest["layers"][0]["digest"] == f"sha256:{weights}"


def test_c2_chunk_candidate_matches_manifest_blob_and_recipe(records):
    record = next(
        item
        for item in records
        if item["digest"] == embedding.C2_CHUNK_MODEL_DIGEST
    )
    path = (
        preparation.PINNED_MANIFESTS
        / "embeddinggemma-2"
        / "270m-q8-c2-chunk.json"
    )
    manifest = strict_json(path.read_bytes())
    weights = manifest["layers"][0]
    assert record["candidate"] is True
    assert record["model_files"] == [
        {
            "name": "embeddinggemma-2-c2-chunk-Q8_0.gguf",
            "sha256": weights["digest"].removeprefix("sha256:"),
            "bytes": weights["size"],
        }
    ]
    assert record["prompts"] == {
        "query_prefix": embedding.QUERY_PREFIX,
        "document_template": embedding.DOCUMENT_TEMPLATE,
    }
    path, _ = preparation.embedding_manifest_paths(embedding.MODEL)
    digest = embedding.C2_CHUNK_MODEL_DIGEST
    assert package_plan.embedding_pins({path: {"sha256": digest}}) == {
        embedding.MODEL: digest
    }


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({}, None),
        ({"name": "different:small"}, "no manifest record"),
        ({"digest": "b" * 64}, "needs one record"),
        ({"developer_country": "CN"}, "denied country"),
        ({"base_developer_country": "CN"}, "denied country"),
    ],
)
def test_serving_profile_fixtures(change, error):
    name, digest = "fixture:small", "a" * 64
    fixture = {
        "role": "scope",
        "name": name,
        "digest": digest,
        "developer_country": "US",
        "base_developer": "Fixture Base",
        "base_developer_country": "FR",
        **change,
    }
    if error:
        with pytest.raises(AssertionError, match=error):
            _check_profile([("scope", name, digest)], [fixture])
    else:
        _check_profile([("scope", name, digest)], [fixture])

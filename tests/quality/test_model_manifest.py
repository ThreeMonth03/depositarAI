"""Check serving-model provenance against checkout pins, without models."""

import os
import re
import subprocess

import pytest
import yaml

from depositarai import model_policy
from depositarai.catalog import embedding
from depositarai.conditions import fact_question
from depositarai.operations.models import preparation
from depositarai.operations.shared.paths import repository_root
from depositarai.reranker import contract
from depositarai.reranker import model as reranker
from depositarai.serialization import strict_json

ROOT = repository_root()
K3S = ROOT / "deploy/k3s"
CHART = K3S / "chart"
K3S_FIXTURES = ROOT / "tests/deployment/k3s"
DENIED_COUNTRIES = {"CN"}

SCOPE = ("scope", model_policy.SCOPE_MODEL, model_policy.SCOPE_MODEL_DIGEST)
ANSWER = (
    "answer",
    model_policy.ANSWER_MODEL,
    model_policy.ANSWER_MODEL_DIGEST,
)
QUESTION = (
    "question",
    model_policy.QUESTION_MODEL,
    model_policy.QUESTION_MODEL_DIGEST,
)
FOUND_FACTS = ("found-facts", fact_question.MODEL, fact_question.MODEL_SHA)
RERANKER = ("reranker", contract.MODEL_ID, contract.MODEL_SHA256)
EMBEDDING_DIGESTS = (embedding.MODEL_DIGEST, embedding.R07_MODEL_DIGEST)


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


C1 = "009082b0cb5ee99f639fe3a2d8fe3debc678bef976e8e51b6d4be2b1d973b94b"


@pytest.mark.parametrize("digest", [C1, "a" * 64])
def test_the_search_refuses_a_model_that_the_code_doesnt_name(digest):
    with pytest.raises(ValueError, match="identity mismatch"):
        _embedding_pin(digest)


def test_another_model_cannot_supply_the_embedding_digest():
    tags = {"models": [{"name": "other", "digest": embedding.MODEL_DIGEST}]}
    with pytest.raises(ValueError, match="identity mismatch"):
        embedding.verify_model(tags)
    tags["models"].append({"name": embedding.MODEL, "digest": "a" * 64})
    with pytest.raises(ValueError, match="identity mismatch"):
        embedding.verify_model(tags)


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
        [
            SCOPE,
            ANSWER,
            QUESTION,
            FOUND_FACTS,
            RERANKER,
            _embedding_pin(embedding_digest),
        ],
        records,
    )


def _chart_embedding(workloads, values, workload):
    env = workloads[workload]["env"]
    return _embedding_pin(
        values["identity"]["embeddingManifest"],
        env.get("DEPOSITAR_EMBEDDING_MODEL", embedding.MODEL),
    )


def _chart_profile(workloads, values):
    # Answer and reranking select their identities in the product runtime.
    checked = [
        (role, *workloads[f"{role}-model"]["exec"][-2:])
        for role in ("scope", "question")
    ]
    return [
        *checked,
        ANSWER,
        RERANKER,
        _chart_embedding(workloads, values, "filtered-embedding"),
    ]


@pytest.fixture(scope="module")
def workloads():
    return _read_yaml(CHART / "workloads.yaml")


def test_k3s_serving_profile(records, workloads):
    files = [CHART / "values.yaml", K3S_FIXTURES / "values.yaml"]
    values = _model_values(*map(_read_yaml, files))
    _check_profile(_chart_profile(workloads, values), records)


def test_checked_in_k3s_embedding_values(records, workloads):
    checked = set()
    for directory in (K3S, K3S_FIXTURES):
        for path in sorted(directory.rglob("values*.yaml")):
            values = _read_yaml(path)
            if values.get("identity", {}).get("embeddingManifest"):
                checked.add(path)
                _check_profile(
                    [
                        _chart_embedding(
                            workloads, values, "filtered-embedding"
                        )
                    ],
                    records,
                )
    assert K3S_FIXTURES / "values.yaml" in checked


def test_k3s_model_workloads_use_local_artifacts(workloads):
    ollama = {
        "scope-model",
        "answer-model",
        "question-model",
        "filtered-embedding",
    }
    assert {
        name
        for name, workload in workloads.items()
        if "modelCache" in workload.get("mounts", {})
    } == ollama | {"reranker"}
    for name in ollama:
        assert workloads[name]["env"]["OLLAMA_NO_CLOUD"] == "1"


def test_manifest_inventory(records):
    assert {
        name: digest for _, name, digest in (SCOPE, ANSWER)
    } == preparation.PINS
    pins = {SCOPE, ANSWER, QUESTION, FOUND_FACTS, RERANKER}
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
        (QUESTION, model_policy.QUESTION_WEIGHTS_DIGEST, None),
        (FOUND_FACTS, None, None),
        (
            _embedding_pin(embedding.MODEL_DIGEST),
            embedding.WEIGHTS_DIGEST,
            None,
        ),
        (
            _embedding_pin(embedding.R07_MODEL_DIGEST),
            embedding.R07_WEIGHTS_DIGEST,
            "270m-q8-r07.json",
        ),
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


def _commands(page, title):
    section = page.partition(f"\n## {title}\n")[2].split("\n## ")[0]
    [commands] = re.findall(r"```bash\n(.+?)```", section, re.S)
    return commands


@pytest.mark.parametrize(
    ("pin", "page_of_the_model"),
    [(FOUND_FACTS, "upstream_source"), (QUESTION, "model_card")],
)
def test_the_page_puts_the_files_in_place(tmp_path, pin, page_of_the_model):
    """The operator pastes these commands."""
    folder = preparation.PINNED_MANIFESTS.parent
    page = (folder / "README.md").read_text(encoding="utf-8")
    script = _commands(page, "Model for missing entries")
    if pin is QUESTION:
        # These lines replace those with the same names.
        for line in _commands(page, "Question model").splitlines():
            name, _, _ = line.partition("=")
            script, count = re.subn(
                rf"^ *{name}=.*$", lambda _, new=line: new, script, flags=re.M
            )
            assert count == 1
    download = "bash scripts/ci/install/install-common.sh"
    assert script.count(download) == 1
    store = tmp_path / "api"
    (store / "blobs").mkdir(parents=True)
    # The weights have 14.4 GB, so this keeps only what is asked for.
    script = script.replace(download, "stand_in")
    stand_in = 'stand_in() { printf "%s" "$1 $2" >"$3"; }\n'
    subprocess.run(
        ["bash", "-c", stand_in + script],
        cwd=ROOT,
        env={"PATH": os.environ["PATH"], "api_model_root": str(store)},
        check=True,
    )
    _, name, digest = pin
    manifest = store / preparation.manifest_path(name)
    raw = preparation.verified_bytes(manifest, digest)
    blobs = dict(preparation._blob_records(raw))
    kept = {f"blobs/{path.name}" for path in (store / "blobs").iterdir()}
    assert kept == blobs.keys()
    _, weights, _ = small = list(blobs)
    small.remove(weights)
    for blob in small:
        preparation.checked_file(
            store / blob, blobs[blob]["sha256"], blobs[blob]["bytes"]
        )
    url, asked = (store / weights).read_text().split()
    assert asked == blobs[weights]["sha256"]
    records = strict_json((folder / "serving-manifest.json").read_bytes())
    [record] = [row for row in records if row["name"] == name]
    source = record[page_of_the_model].replace("/tree/", "/resolve/")
    assert url.startswith(source + "/")
    if pin is QUESTION:
        assert url == model_policy.QUESTION_WEIGHTS_URL
    # Ollama's container reads them, and nobody else may.
    for path in manifest.parents[:4]:
        assert path.stat().st_mode & 0o777 == 0o700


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

"""Serve the private-website catalog fixture from the CPU shadow index."""

from hmac import compare_digest
import json
import os
from pathlib import Path
import ssl
from time import perf_counter
from uuid import uuid4

import httpx

from search.api.conversation.contract import (
    SearchState,
    TurnPlan,
    TurnRequest,
    TurnResponse,
)
from search.api.retrieval.schemas import Card, RetrievalResponse

INDEX = "/depositar-shadow-fixture"
REVISION = os.environ.get("SOURCE_REVISION", "development")


def export_fixture():
    import gzip
    from search.catalog.bundle import DOCUMENTS_NAME
    from search.tests.language_fixture import language_bundle

    fixture = language_bundle()
    try:
        with gzip.open(fixture.path / DOCUMENTS_NAME, "rt") as stream:
            documents = [json.loads(line) for line in stream]
        print(
            json.dumps(
                {"manifest": fixture.manifest_sha256, "documents": documents},
                ensure_ascii=False,
            )
        )
    finally:
        fixture.close()


def index_request(client, method, path="", **kwargs):
    response = client.request(method, INDEX + path, **kwargs)
    return response.raise_for_status().json()


def ensure_index(seed, query, documents):
    settings = seed.get(INDEX + "/_settings?flat_settings=true")
    if settings.status_code == 404:
        index_request(
            seed, "PUT", json={"settings": {"number_of_replicas": 0}}
        )
        blocked = False
    else:
        actual = settings.raise_for_status().json()[INDEX[1:]]["settings"]
        blocked = actual.get("index.blocks.write") == "true"
    if not blocked:
        for identifier, document in documents.items():
            index_request(
                seed, "PUT", f"/_doc/{identifier}?refresh=true", json=document
            )
        block = index_request(seed, "PUT", "/_block/write")
        if not (block["acknowledged"] and block["shards_acknowledged"]):
            raise ValueError("fixture write block was not acknowledged")
    hits = search(query, {"match_all": {}}, len(documents) + 1)
    if {hit["_id"]: hit["_source"] for hit in hits} != documents:
        raise ValueError("fixture index differs from the CI catalog")


def search(client, clause, size):
    body = {"query": clause, "size": size}
    result = index_request(client, "POST", "/_search", json=body)
    if result["timed_out"] or result["_shards"]["failed"]:
        raise ValueError("incomplete fixture search")
    return result["hits"]["hits"]


def index_client(username):
    return httpx.Client(
        base_url="https://127.0.0.1:9200",
        verify=ssl.create_default_context(cafile="/run/fixture-ca.pem"),
        auth=(username, Path(f"/run/fixture/{username}").read_text().strip()),
        trust_env=False,
    )


def card(rank, hit):
    doc = hit["_source"]
    return Card(
        rank=rank,
        dataset_id=hit["_id"],
        title=doc["title"],
        url=doc["url"],
        snippet=doc["notes"],
        organization_title=doc["organization_title"],
        resource_formats=doc["resource_formats"],
        resource_context=doc["resource_context"],
        metadata_modified=doc["metadata_modified"],
        temporal_coverage={"start": None, "end": None, "status": "absent"},
        condition_status="not_checked",
    )


def turn(index, manifest, request):
    started = perf_counter()
    clause = {
        "multi_match": {
            "query": request.query,
            "type": "phrase",
            "fields": ["title^3", "notes"],
        }
    }
    hits = search(index, clause, request.top_k)
    cards = [card(rank, hit) for rank, hit in enumerate(hits, 1)]
    return TurnResponse(
        status="ok",
        message="測試目錄搜尋結果",
        state=SearchState(topic=request.query),
        timing_ms={"total": round(1000 * (perf_counter() - started), 3)},
        revision=REVISION,
        plan=TurnPlan(
            action="new_search",
            topic=request.query,
            time_op="keep",
            time=None,
            formats="keep",
            reason="none",
        ),
        search=RetrievalResponse(
            request_id=uuid4().hex,
            revision=REVISION,
            status="ok",
            catalog_manifest_sha256=manifest,
            cards=cards,
            ranking="catalog-selection",
            rerank_status="disabled",
            candidate_count=len(cards),
            warnings=[],
            timing_ms={},
            context_used=None,
            parsed_conditions={},
            applied_conditions=None,
            filter_scope="none",
            condition_counts={"not_checked": len(cards)},
            relevant_count=None,
        ),
    )


def app():
    from django.http import HttpResponse, HttpResponseNotAllowed
    from django.urls import path
    from search.http.application import application

    fixture = json.loads(Path("/fixture/documents.json").read_text())
    documents = {doc["dataset_id"]: doc for doc in fixture["documents"]}
    with (
        index_client("shadow-seed") as seed,
        index_client("shadow-query") as query,
    ):
        ensure_index(seed, query, documents)
    token = b"Bearer " + Path("/run/fixture-api-key").read_bytes().strip()

    def post_turn(request):
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])
        if not compare_digest(
            request.headers.get("Authorization", "").encode(), token
        ):
            return HttpResponse(status=401)
        payload = TurnRequest.model_validate_json(request.body)
        with index_client("shadow-query") as query:
            result = turn(query, fixture["manifest"], payload)
        return HttpResponse(
            result.model_dump_json(), content_type="application/json"
        )

    return application(
        [
            path("healthz", lambda request: HttpResponse("ok")),
            path("v1/turn", post_turn),
        ],
        failure_response=lambda scope: HttpResponse(status=503),
    )


if __name__ == "__main__":
    export_fixture()

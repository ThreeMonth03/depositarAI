"""Query one sealed OpenSearch catalog with shared lexical/vector filters."""

from ..shared.catalog import sealed_bundle
from ..shared.backend import current_deadline
from ..shared.stages import current_trace
from search.catalog.codec import _json_wire_copy
from search.catalog.embedding import MODEL, MODEL_DIGEST
from search.catalog.errors import UnsafeQuery
from search.catalog.query import MAX_ALTERNATES, normalize_query
from search.catalog.resources import validate_resource_context

import base64
from functools import lru_cache
import hashlib
import json
import math
import os
from pathlib import Path
import re
import ssl
import stat
import urllib.request

from .metadata import card_coverage
from .results import (
    MAX_RETRIEVED,
    METADATA_FIELDS,
    RANKING,
    ValidatedSearch,
)
from .query import retrieval_query
from search.transport.http import HTTPRequest, UrllibTransport, _NoRedirect

from search import eligibility
from search.planning import index_filters as filters
from search.planning.conditions import (
    ADDED_FORMATS,
    classify,
    declared_added_formats,
    validate_conditions,
)
from search.planning.predicates import project
from search.secrets import read_secret
from search.serialization import strict_json
from ..shared.peers import service_address

INDEX_RE = re.compile(r"fess\.[0-9]{14,20}\Z")


def load_binding(path, bundle):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_mode & 0o777 not in (0o400, 0o600)
            or info.st_nlink != 1
        ):
            raise ValueError("untrusted index binding")
        raw = os.read(fd, 4097)
        if len(raw) > 4096:
            raise ValueError("binding size cap")
        value = strict_json(raw)
    finally:
        os.close(fd)
    if (
        type(value) is not dict
        or set(value)
        != {"index", "manifest_sha256", "bundle_id", "projection_schema"}
        or type(value["index"]) is not str
        or not INDEX_RE.fullmatch(value["index"])
        or value["manifest_sha256"] != bundle.manifest_sha256
        or value["bundle_id"] != bundle.bundle_id
        or value["projection_schema"] != filters.VERSION
    ):
        raise ValueError("index binding mismatch")
    return value


class IndexClient:
    declared_urls = None

    def __init__(self, bundle, withdrawn):
        self.bundle = bundle
        self.withdrawn = withdrawn
        self.binding = load_binding(Path("/run/index/binding.json"), bundle)
        # DNS must resolve to one private peer; the fixed CA AND TLS hostname
        # authenticate OpenSearch. No proxy, redirect or caller-chosen URL.
        service_address("opensearch-search", 9200)
        self.origin = "https://opensearch-search:9200"
        self.transport = UrllibTransport()
        context = ssl.create_default_context(cafile="/run/index/root-ca.pem")
        self.transport._opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            _NoRedirect(),
            urllib.request.HTTPSHandler(context=context),
        )
        self.embedding_origin = service_address("filtered-embedding", 11434)
        self.embedding_transport = UrllibTransport()
        self.by_id = {r["dataset_id"]: r for r in bundle.documents}

    @staticmethod
    def json_request(transport, url, payload=None, *, authorization=None):
        headers = [("Content-Type", "application/json")]
        if authorization:
            headers.append(("Authorization", authorization))
        request = HTTPRequest(
            "POST" if payload is not None else "GET",
            url,
            tuple(headers),
            json.dumps(payload, allow_nan=False).encode()
            if payload is not None
            else None,
        )
        deadline = current_deadline.get()
        timeout = 11 if deadline is None else min(11, deadline.remaining())
        try:
            response = transport.send(
                request, timeout=timeout, max_bytes=2 * 1024**2
            )
        finally:
            if deadline is not None:
                deadline.remaining()
        if response.status != 200 or response.url != url:
            raise ValueError("index dependency unavailable")
        return strict_json(response.body)

    def embed(self, queries):
        """Return the embedding of each query text, from one request."""
        tags = self.json_request(
            self.embedding_transport, self.embedding_origin + "/api/tags"
        )
        if [
            m.get("digest")
            for m in tags.get("models", [])
            if m.get("name") == MODEL
        ] != [MODEL_DIGEST]:
            raise ValueError("embedding identity mismatch")
        data = self.json_request(
            self.embedding_transport,
            self.embedding_origin + "/api/embed",
            {
                "model": MODEL,
                "input": [normalize_query(query) for query in queries],
                "truncate": False,
                "keep_alive": "5m",
                "options": {"num_gpu": 0, "num_thread": 8},
            },
        )
        if data.get("model") != MODEL or len(
            data.get("embeddings", [])
        ) != len(queries):
            raise ValueError("embedding response mismatch")
        return data["embeddings"]

    def retrieve(self, query, conditions, branch, vector):
        body = retrieval_query(
            query,
            conditions,
            self.bundle.bundle_id,
            branch=branch,
            vector=vector,
            declared_urls=self.declared_urls,
            withdrawn_urls=[
                row["url"]
                for row in self.bundle.documents
                if row["dataset_id"] in self.withdrawn
            ],
        )
        body["_source"] = [
            "dataset_id",
            "url",
            "role",
            "label",
            "virtual_host",
            "depositar_document_sha256",
            "resource_context",
            filters.FIELD,
        ]
        password = read_secret(Path("/run/secrets/index_query_password"))
        auth = (
            "Basic "
            + base64.b64encode(
                ("depositar_filtered:" + password).encode()
            ).decode()
        )
        response = self.json_request(
            self.transport,
            self.origin + "/" + self.binding["index"] + "/_search",
            body,
            authorization=auth,
        )
        return validate_hits(
            response,
            self.bundle,
            self.binding["index"],
            conditions,
            self.withdrawn,
        )


def _classified_hit(identifier, metadata, conditions):
    status = classify(
        project(metadata),
        conditions,
        declared=declared_added_formats(metadata),
    )
    trace = current_trace.get()
    if trace is not None:
        trace.checked_index(
            identifier, status if conditions else "not_checked"
        )
    return status


def validate_hits(response, bundle, index, conditions, withdrawn):
    """Return ``(dataset ID, score)`` for hits that obey the sealed catalog.

    The query excluded proven condition mismatches and withdrawn datasets,
    so a hit that is either means the index ignored its filter. That fails
    the search rather than quietly returning fewer results.
    """
    shards = response.get("_shards", {})
    if (
        response.get("timed_out") is not False
        or response.get("terminated_early", False)
        or type(shards.get("total")) is not int
        or shards["total"] < 1
        or shards.get("failed") != 0
        or shards.get("successful") != shards["total"]
    ):
        raise ValueError("partial native retrieval")
    hits = response.get("hits", {}).get("hits")
    if type(hits) is not list or len(hits) > 20:
        raise ValueError("invalid index hits")
    by_id = {r["dataset_id"]: r for r in bundle.documents}
    hashes = {
        url: digest for url, _, digest in bundle.expected_inventory_entries
    }
    seen, result = set(), []
    for hit in hits:
        source = hit["_source"]
        identifier = source["dataset_id"]
        document = by_id[identifier]
        expected = filters.metadata(
            bundle.condition_metadata[identifier], bundle.bundle_id
        )
        score = hit["_score"]
        context = validate_resource_context(source.get("resource_context"))
        if (
            hit["_index"] != index
            or identifier in seen
            or identifier in withdrawn
            or source.get("url") != document["url"]
            or source.get("depositar_document_sha256")
            != hashes[document["url"]]
            or context != _json_wire_copy(document["resource_context"])
            or source.get(filters.FIELD) != expected
            or any(
                source.get(k) != list(document[k])
                for k in ("role", "label", "virtual_host")
            )
            or _classified_hit(
                identifier, bundle.condition_metadata[identifier], conditions
            )
            == "outside"
            or type(score) not in (int, float)
            or not math.isfinite(score)
        ):
            raise ValueError("index hit violates sealed catalog")
        seen.add(identifier)
        result.append((identifier, score))
    trace = current_trace.get()
    if trace is not None:
        trace.index_checked()
    return result


def withdrawn_ids(value):
    """Validate the withdrawn dataset IDs a retrieve request excludes.

    :raises ValueError: unless *value* is a list of at most
        ``eligibility.MAX_DATASETS`` distinct dataset IDs.
    """
    if (
        type(value) is not list
        or len(value) > eligibility.MAX_DATASETS
        or any(
            type(key) is not str or not eligibility.DATASET_ID.fullmatch(key)
            for key in value
        )
        or len(set(value)) != len(value)
    ):
        raise ValueError("invalid withdrawn dataset IDs")
    return frozenset(value)


def alternate_queries(value, query):
    """Validate the other forms a retrieve request also searches with.

    :param query: the request's normalized query.
    :raises ValueError: unless *value* is a list of at most
        ``MAX_ALTERNATES`` distinct normalized query texts other than
        *query*.
    """
    if (
        type(value) is not list
        or len(value) > MAX_ALTERNATES
        or any(type(text) is not str for text in value)
    ):
        raise ValueError("invalid alternate queries")
    try:
        texts = [normalize_query(text) for text in value]
    except UnsafeQuery:
        raise ValueError("invalid alternate queries") from None
    if texts != value or len(set(texts)) != len(texts) or query in texts:
        raise ValueError("invalid alternate queries")
    return texts


@lru_cache(maxsize=1)
def _declared_format_urls(settings):
    bundle = sealed_bundle(settings)
    result = {name: [] for name in ADDED_FORMATS}
    for row in bundle.documents:
        metadata = bundle.condition_metadata[row["dataset_id"]]
        for name in declared_added_formats(metadata):
            result[name].append(row["url"])
    return result


def search(payload, settings):
    """Retrieve fused candidates for one bounded request.

    ``alternates`` is optional: other forms of the query, such as its
    translation, that both branches also search with (see
    RetrievalEngine.retrieve_candidates).
    """
    if type(payload) is not dict or set(payload) - {"alternates"} != {
        "query",
        "top_k",
        "conditions",
        "withdrawn",
    }:
        raise ValueError("index request shape")
    query = normalize_query(payload["query"])
    queries = [query, *alternate_queries(payload.get("alternates", []), query)]
    if (
        type(payload["top_k"]) is not int
        or not 1 <= payload["top_k"] <= MAX_RETRIEVED
    ):
        raise ValueError("index top_k bound")
    conditions = payload["conditions"]
    checked = validate_conditions(conditions)
    if "bbox" in conditions:
        raise ValueError("geographic retrieval is not enabled")
    withdrawn = withdrawn_ids(payload["withdrawn"])
    bundle = sealed_bundle(settings)
    _, include, exclude = checked.get("formats", (None, (), ()))
    added = set(ADDED_FORMATS).intersection((*include, *exclude))
    client = IndexClient(bundle, withdrawn)
    if added:
        client.declared_urls = _declared_format_urls(settings)
    from .pipeline import retrieve_with_embedding

    fused, branches = retrieve_with_embedding(
        client, queries, conditions, payload["top_k"]
    )
    by_id = client.by_id
    results = []
    for hit in fused:
        row = {k: _json_wire_copy(by_id[hit.id][k]) for k in METADATA_FIELDS}
        metadata = bundle.condition_metadata[hit.id]
        if inferred := metadata.get("inferred_language"):
            row["inferred_language"] = inferred
        row.update(
            language=list(metadata.get("language", ())),
            resource_context=_json_wire_copy(
                by_id[hit.id]["resource_context"]
            ),
            temporal_coverage=card_coverage(metadata),
            rank_fusion_score=hit.score,
            searchers=[
                label
                for branch, label in (
                    ("lexical", "opensearch-bm25"),
                    ("vector", "opensearch-knn"),
                )
                if hit.id in branches[branch]
            ],
        )
        results.append(row)
    envelope = {
        "manifest_sha256": bundle.manifest_sha256,
        "query_sha256": hashlib.sha256(query.encode()).hexdigest(),
        "conditions": conditions,
        "ranking": RANKING,
        "results": results,
    }
    ValidatedSearch.from_report(
        query,
        envelope,
        conditions=conditions,
        manifest_sha256=settings.manifest_sha256,
        maximum=payload["top_k"],
    )
    return envelope

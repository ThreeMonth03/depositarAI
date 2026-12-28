"""Query one sealed OpenSearch catalog with shared lexical/vector filters."""

import base64
import hashlib
import math
import os
import ssl
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from functools import cached_property, lru_cache
from pathlib import Path
from typing import Any, Literal

from depositarai import eligibility
from depositarai.api.shared.admission import (
    PLAIN_SEARCH_CAPACITY,
    SEARCH_CAPACITY,
)
from depositarai.api.shared.backend_contract import current_deadline
from depositarai.api.shared.catalog import (
    card_citation,
    catalog_display_metadata,
    sealed_bundle,
)
from depositarai.api.shared.catalog_limits import (
    MAX_PUBLIC_KEYS,
    MAX_RETRIEVED,
)
from depositarai.api.shared.config import Settings
from depositarai.api.shared.model_slots import send_model
from depositarai.api.shared.service_address import service_address
from depositarai.api.shared.setup_errors import SetupError
from depositarai.api.shared.stages import RankedHit, current_trace
from depositarai.catalog import embedding, spatial
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.choices import CHOICES
from depositarai.catalog.codec import matches_catalog
from depositarai.catalog.errors import UnsafeQueryError
from depositarai.catalog.index_name import (
    scoped_query_user,
    valid_catalog_index,
)
from depositarai.catalog.index_response import complete_shards
from depositarai.catalog.query import (
    AREA_RESERVE,
    MAX_ALTERNATES,
    MAX_TOP_K,
    normalize_query,
)
from depositarai.catalog.resources import validate_resource_context
from depositarai.catalog.search_terms import search_terms
from depositarai.ckan_ids import CKAN_UUID
from depositarai.conditions import index_fields as filters
from depositarai.conditions.predicates import (
    choice_state,
    combine,
    condition_fields,
    project_time,
)
from depositarai.conditions.query import (
    ADDED_FORMATS,
    classify_parts,
    is_area_preference,
    is_map_area,
    supplemental_formats,
    validate_conditions,
)
from depositarai.private_files import is_private_file
from depositarai.secrets import read_secret
from depositarai.serialization import mutable_json, strict_json
from depositarai.transport.http import (
    HTTPRequest,
    HTTPTransport,
    UrllibTransport,
)

from .query import (
    catalog_filter,
    drawn_area,
    one_of,
    removal_examples_query,
    retrieval_query,
    with_inferred_towns,
)
from .results import (
    METADATA_FIELDS,
    RANKING,
    SEARCHERS,
    ValidatedSearch,
    card_fields,
)

_AREA_RECALL_WAIT_S = 0.25
# Pair each admitted search's recall with an in-area request on a bounded pool.
_area_recall_workers = ThreadPoolExecutor(
    max_workers=PLAIN_SEARCH_CAPACITY + SEARCH_CAPACITY,
    thread_name_prefix="area-recall",
)


def load_binding(path: Path, bundle: CatalogBundle):
    if not matches_catalog(
        bundle.embedding_identity, os.environ.get(embedding.API_MANIFEST)
    ):
        raise SetupError(embedding.CATALOG_MISMATCH)
    fd = os.open(
        path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
    )
    try:
        if not is_private_file(os.fstat(fd), (0o400, 0o600)):
            raise SetupError("index binding: expected a file with mode 0600")
        raw = os.read(fd, 4097)
        if len(raw) > 4096:
            raise SetupError("index binding: expected at most 4096 bytes")
        value = strict_json(raw)
    finally:
        os.close(fd)
    expected = {
        "manifest_sha256": bundle.manifest_sha256,
        "bundle_id": bundle.bundle_id,
        "projection_schema": filters.VERSION,
    }
    keys = {"index", "username", *expected}
    if type(value) is not dict or value.keys() != keys:
        raise SetupError(
            f"index binding: expected the keys {', '.join(sorted(keys))}"
        )
    for key, wanted in expected.items():
        if value[key] != wanted:
            raise SetupError(f"index binding: {key}: expected {wanted}")
    if not valid_catalog_index(value["index"], bundle.bundle_id):
        raise SetupError("index binding: index: expected one of this bundle")
    if value["username"] != scoped_query_user(value["index"]):
        raise SetupError(
            "index binding: username: expected the index's query user"
        )
    return value


class EmbeddingTransport:
    def __init__(self, transport: HTTPTransport):
        self.transport = transport

    def send(self, request: HTTPRequest, *, timeout: float, max_bytes: int):
        return send_model(
            "embedding",
            self.transport,
            request,
            timeout=timeout,
            max_bytes=max_bytes,
        )


class IndexClient:
    format_keys: dict[str, list[str]] | None = None
    title_periods: Mapping[str, tuple[int, int]] | None = None
    area_ids: frozenset[str] | None = None
    area_filter: Mapping[str, object] | None = None
    map_area = False
    exact_urls: tuple[str, ...] = ()

    def __init__(
        self, bundle: CatalogBundle, excluded: AbstractSet[str] | tuple[()]
    ):
        self.bundle = bundle
        self.excluded = excluded
        self.binding = load_binding(Path("/run/index/binding.json"), bundle)
        # DNS must resolve to one private peer; the fixed CA AND TLS hostname
        # authenticate OpenSearch. No proxy, redirect or caller-chosen URL.
        service_address("opensearch-search", 9200)
        self.origin = "https://opensearch-search:9200"
        context = ssl.create_default_context(cafile="/run/index/root-ca.pem")
        self.transport = UrllibTransport(context=context)
        self.embedding_transport = UrllibTransport()
        self.by_id = bundle.by_id

    @staticmethod
    def json_request(
        transport: HTTPTransport,
        url: str,
        payload: Mapping[str, Any] | None = None,
        *,
        authorization: str | None = None,
    ):
        headers = (("Authorization", authorization),) if authorization else ()
        deadline = current_deadline.get()
        timeout = 11 if deadline is None else min(11, deadline.remaining())
        try:
            return embedding.json_request(
                transport, url, payload, timeout=timeout, headers=headers
            )
        finally:
            if deadline is not None:
                deadline.remaining()

    def embed(self, queries: Sequence[str]):
        """Return the embedding of each query text, from one request."""
        origin = service_address("filtered-embedding", 11434)
        tags = self.json_request(
            self.embedding_transport, origin + "/api/tags"
        )
        embedding.verify_model(tags, os.environ.get(embedding.API_MANIFEST))
        prompts = [
            embedding.QUERY_PREFIX + normalize_query(query)
            for query in queries
        ]
        # The original query can have several ranking forms with equal text.
        inputs = list(dict.fromkeys(prompts))
        data = self.json_request(
            EmbeddingTransport(self.embedding_transport),
            origin + "/api/embed",
            {
                **embedding.request_payload(inputs, truncate=False),
                "keep_alive": -1,
            },
        )
        by_prompt = dict(
            zip(inputs, embedding.decode(data, len(inputs)), strict=True)
        )
        return [list(by_prompt[prompt]) for prompt in prompts]

    def _search(self, body: Mapping[str, Any]):
        password = read_secret(Path("/run/secrets/index_query_password"))
        token = base64.b64encode(
            (self.binding["username"] + ":" + password).encode()
        ).decode()
        url = self.origin + "/" + self.binding["index"] + "/_search"
        return self.json_request(
            self.transport, url, body, authorization="Basic " + token
        )

    def area_members(self, clause: Mapping[str, Any]):
        """Get geometry intersections once before both recall branches."""
        response = self._search(
            {
                "size": len(self.by_id),
                "timeout": "10s",
                "track_total_hits": True,
                "_source": False,
                "query": {
                    "bool": {
                        "filter": [
                            catalog_filter(self.bundle.bundle_id),
                            clause,
                        ]
                    }
                },
            }
        )
        hits = complete_hits(response, len(self.by_id))
        # The request has room for the whole catalog, even when every
        # dataset intersects. There can be no second page.
        if len(hits) != response["hits"]["total"]["value"]:
            raise ValueError("incomplete area hits")
        members = frozenset(hit["_id"] for hit in hits)
        if (
            len(members) != len(hits)
            or any(hit["_index"] != self.binding["index"] for hit in hits)
            or not members <= self.by_id.keys()
            or any(
                self.bundle.condition_metadata[key]["extent"]["provenance"]
                == "unknown"
                for key in members
            )
        ):
            raise ValueError("area hits disagree with the sealed catalog")
        return members

    def retrieve(
        self,
        query: str,
        conditions: Mapping[str, Any],
        branch: str,
        vector: list[float] | None,
    ):
        args = (query, conditions, branch, vector)
        area_ids = self.area_ids
        if not area_ids:
            return self._recall(*args)
        area_future = _area_recall_workers.submit(
            copy_context().run, self._recall, *args, in_area_only=True
        )
        try:
            hits = self._recall(*args)
            try:
                inside = area_future.result(
                    timeout=self._in_area_wait(hits, area_ids)
                )
            except Exception:
                if self.map_area:
                    raise
                if (trace := current_trace.get()) is not None:
                    trace.supplemental_recall_failed()
                return hits
        finally:
            area_future.cancel()
        known = {key for key, _ in hits}
        reserve = min(AREA_RESERVE, MAX_RETRIEVED - len(hits))
        return hits + [hit for hit in inside if hit[0] not in known][:reserve]

    def _in_area_wait(
        self, hits: Sequence[tuple[str, float]], area_ids: frozenset[str]
    ):
        deadline = current_deadline.get()
        # Map search needs the in-area ranking and the unknown ranking.
        if self.map_area:
            return deadline.remaining() if deadline is not None else None
        if len(hits) == MAX_TOP_K and area_ids.issuperset(
            key for key, _ in hits
        ):
            return 0
        if deadline is None:
            return _AREA_RECALL_WAIT_S
        # Leave time for required recall on the shared deadline.
        return min(_AREA_RECALL_WAIT_S, max(0, deadline.seconds_left() / 2))

    @cached_property
    def dataset_filter(self):
        """Leave out the excluded datasets, or name the others if fewer."""
        if not self.excluded:
            return None
        left_out = {key for key in self.excluded if key in self.by_id}
        if 2 * len(left_out) > len(self.by_id):
            return one_of(sorted(self.by_id.keys() - left_out))
        return {"bool": {"must_not": [one_of(sorted(left_out))]}}

    def _recall(
        self,
        query: str,
        conditions: Mapping[str, Any],
        branch: str,
        vector: list[float] | None,
        *,
        in_area_only: bool = False,
    ):
        scope: Literal["any", "inside", "unknown"] = "any"
        if in_area_only:
            scope = "inside"
        elif self.map_area and branch != "exact":
            scope = "unknown"
        body = retrieval_query(
            query,
            conditions,
            self.bundle.bundle_id,
            branch=branch,
            vector=vector,
            format_keys=self.format_keys,
            title_periods=self.title_periods,
            area_filter=self.area_filter,
            area_scope=scope,
            exact_urls=self.exact_urls,
            dataset_filter=self.dataset_filter,
        )
        trace = current_trace.get()
        explanation = trace.explanation if trace else None
        if explanation and branch != "exact" and not in_area_only:
            body["size"] = MAX_RETRIEVED
        hits = self._checked_hits(body, conditions)
        if in_area_only and any(key not in self.area_ids for key, _ in hits):
            raise ValueError("in-area hits disagree with the sealed catalog")
        if branch == "exact":
            if any(
                self.by_id[key]["url"] not in self.exact_urls
                for key, _ in hits
            ):
                raise ValueError("exact hits disagree with the verified keys")
            return hits
        if (
            self.map_area
            and not in_area_only
            and any(key in self.area_ids for key, _ in hits)
        ):
            raise ValueError(
                "unknown-area hits disagree with the sealed catalog"
            )
        if explanation:
            explanation.record_tail(query, branch, hits, MAX_TOP_K)
            return hits[:MAX_TOP_K]
        return hits

    def has_dataset(self, key: str):
        """Check the sealed document by ID without depending on its rank."""
        body = {
            "size": 1,
            "timeout": "10s",
            "track_total_hits": True,
            "query": {
                "bool": {
                    "filter": [
                        catalog_filter(self.bundle.bundle_id),
                        one_of([key]),
                    ]
                }
            },
        }
        hits = self._checked_hits(body, {})
        return len(hits) == 1 and hits[0][0] == key

    def removal_examples(
        self, forms: Sequence[str], candidate_ids: Sequence[str]
    ):
        """Use only verified hits from the selected topic as examples."""
        body = removal_examples_query(
            self.bundle.bundle_id, forms, candidate_ids
        )
        hits = self._checked_hits(body, {})
        if len(hits) > body["size"] or any(
            key not in candidate_ids for key, _ in hits
        ):
            raise ValueError("invalid filter removal examples")
        return hits

    def _search_hits(self, body: dict[str, Any]):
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
        return self._search(body)

    def _checked_hits(
        self, body: dict[str, Any], conditions: Mapping[str, Any]
    ):
        return validate_hits(
            self._search_hits(body),
            self.bundle,
            self.binding["index"],
            conditions,
            self.excluded,
            area_ids=self.area_ids,
            size=body["size"] if body["track_total_hits"] else None,
        )

    def exact_recall(self, query: str, conditions: Mapping[str, Any]):
        return self._recall(query, conditions, "exact", None)


def place_state(
    identifier: str,
    metadata: Mapping[str, Any],
    area_ids: frozenset[str],
    key: str,
):
    extent = metadata.get("extent", spatial.UNKNOWN)
    if extent["provenance"] == "unknown" and not (
        spatial.county_selection(key) and metadata.get("inferred_county")
    ):
        return "unknown"
    if identifier in area_ids:
        return "match"
    if extent["provenance"] == "inferred_region" and key.startswith(
        ("bbox:", "radius:")
    ):
        _, _, partial = drawn_area(key)
        if not partial.isdisjoint(extent["codes"]):
            return "unknown"
    return "outside"


def condition_parts(
    identifier: str,
    metadata: Mapping[str, Any],
    conditions: Mapping[str, Any],
    area_ids: frozenset[str] | None,
):
    """Check a catalog row against each condition.

    The place condition needs the IDs of the datasets in its area.
    """
    # Choices already read the sealed labels, including derived values.
    # Only index fields need the projection of files, dates and bounds.
    needs_projection = not {
        "time",
        "bbox",
        "formats",
        "extensions",
    }.isdisjoint(conditions)
    return classify_parts(
        condition_fields(metadata) if needs_projection else metadata,
        conditions,
        declared=supplemental_formats(metadata)
        if "formats" in conditions
        else (),
        place_state=place_state(
            identifier, metadata, area_ids, conditions["place"]
        )
        if area_ids is not None
        else None,
    )


def inspect_target(
    bundle: CatalogBundle,
    conditions: Mapping[str, Any],
    area_ids: frozenset[str] | None,
    withdrawn: AbstractSet[str],
    queries: Sequence[str] = (),
):
    """Check the same sealed metadata even for a prefiltered dataset."""
    trace = current_trace.get()
    explanation = trace.explanation if trace else None
    if explanation is not None:
        key = explanation.dataset_id
        explanation.terms = queries
        row = bundle.by_id[key]
        explanation.words = search_terms(
            " ".join(
                row[name] for name in ("title", "content", "important_content")
            )
        )
        explanation.filters = conditions
        explanation.withdrawn = key in withdrawn
        explanation.parts = condition_parts(
            key, bundle.condition_metadata[key], conditions, area_ids
        )


def _classified_hit(
    identifier: str,
    metadata: Mapping[str, Any],
    conditions: Mapping[str, Any],
    area_ids: frozenset[str] | None,
    *,
    record: bool,
):
    parts = condition_parts(identifier, metadata, conditions, area_ids)
    status = combine(parts.values())
    trace = current_trace.get()
    if trace is not None and record:
        trace.checked_index(
            identifier, status if conditions else "not_checked"
        )
    return status


def complete_hits(response: Mapping[str, Any], size: int | None):
    """Require a complete page, including its exact total when requested."""
    if (
        type(response) is not dict
        or "error" in response
        or response.get("timed_out") is not False
        or response.get("terminated_early", False) is not False
        or not complete_shards(response)
    ):
        raise ValueError("partial native retrieval")
    page = response.get("hits")
    if type(page) is not dict or type(page.get("hits")) is not list:
        raise ValueError("invalid index hits")
    hits = page["hits"]
    if size is not None:
        total = page.get("total")
        if (
            type(total) is not dict
            or total.get("relation") != "eq"
            or type(total.get("value")) is not int
            or len(hits) != min(size, total["value"])
        ):
            raise ValueError("incomplete index page")
    return hits


def validate_hits(
    response: Mapping[str, Any],
    bundle: CatalogBundle,
    index: str,
    conditions: Mapping[str, Any],
    excluded: AbstractSet[str] | tuple[()],
    *,
    area_ids: frozenset[str] | None = None,
    size: int | None = MAX_TOP_K,
):
    """Return ``(dataset ID, score)`` for hits that obey the sealed catalog.

    The query left out proven condition mismatches and excluded datasets,
    so a hit that is either means the index ignored its filter. That fails
    the search rather than quietly returning fewer results.
    """
    hits = complete_hits(response, size)
    trace = current_trace.get()
    if len(hits) > MAX_TOP_K and not (
        size == MAX_RETRIEVED and trace and trace.explanation
    ):
        raise ValueError("invalid index hits")
    seen, result = set(), []
    for hit in hits:
        source = hit["_source"]
        identifier = source["dataset_id"]
        document = bundle.by_id[identifier]
        expected = filters.metadata(
            bundle.condition_metadata[identifier], bundle.bundle_id
        )
        score = hit["_score"]
        context = validate_resource_context(source.get("resource_context"))
        if (
            hit["_index"] != index
            or hit.get("_id") != identifier
            or identifier in seen
            or identifier in excluded
            or source.get("url") != document["url"]
            or source.get("depositar_document_sha256")
            != document["depositar_document_sha256"]
            or context != mutable_json(document["resource_context"])
            or source.get(filters.FIELD) != expected
            or any(
                source.get(k) != list(document[k])
                for k in ("role", "label", "virtual_host")
            )
            or _classified_hit(
                identifier,
                bundle.condition_metadata[identifier],
                conditions,
                area_ids,
                record=len(result) < MAX_TOP_K,
            )
            == "outside"
            or type(score) not in (int, float)
            or not math.isfinite(score)
        ):
            raise ValueError("index hit violates sealed catalog")
        seen.add(identifier)
        result.append((identifier, score))
    if trace is not None:
        trace.index_checked()
    return result


def withdrawn_ids(value: object):
    """Validate the withdrawn dataset IDs a retrieve request excludes.

    :raises ValueError: unless *value* is a list of at most
        ``eligibility.MAX_DATASETS`` distinct dataset IDs.
    """
    if (
        type(value) is not list
        or len(value) > eligibility.MAX_DATASETS
        or any(
            type(key) is not str or not CKAN_UUID.fullmatch(key)
            for key in value
        )
        or len(set(value)) != len(value)
    ):
        raise ValueError("invalid withdrawn dataset IDs")
    return frozenset(value)


def alternate_queries(value: object, query: str):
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
    except UnsafeQueryError:
        raise ValueError("invalid alternate queries") from None
    if texts != value or len(set(texts)) != len(texts) or query in texts:
        raise ValueError("invalid alternate queries")
    return texts


@lru_cache(maxsize=1)
def _title_periods(settings: Settings):
    # Only the sealed catalog records the source of the v8 dates.
    return {
        key: (meta["start_lo"], meta["end_hi"])
        for key, row in sealed_bundle(settings).condition_metadata.items()
        if row.get("title_coverage")
        and (meta := project_time(row))["time_source"] == "title"
    }


@lru_cache(maxsize=1)
def _supplemental_format_ids(settings: Settings):
    bundle = sealed_bundle(settings)
    result = {name: [] for name in ADDED_FORMATS}
    for row in bundle.documents:
        metadata = bundle.condition_metadata[row["dataset_id"]]
        for name in supplemental_formats(metadata):
            result[name].append(row["dataset_id"])
    return result


def outside_choices(bundle: CatalogBundle, query: Mapping[str, Any]):
    """Return the IDs of the datasets that a choice in the query rules out."""
    return frozenset(
        identifier
        for choice in CHOICES
        if choice.name in query
        for values, ids in bundle.ids_by_choice[choice.name].items()
        if choice_state(choice, values, query[choice.name]) == "outside"
        for identifier in ids
    )


def _exact_urls(client: "IndexClient", value: object):
    if type(value) is not list or len(value) > MAX_PUBLIC_KEYS:
        raise ValueError("invalid exact recall IDs")
    ids = withdrawn_ids(value)
    if not ids <= client.by_id.keys():
        raise ValueError("exact recall IDs disagree with the sealed catalog")
    return tuple(
        sorted(
            client.by_id[key]["url"] for key in ids.difference(client.excluded)
        )
    )


@lru_cache(maxsize=32)
def area_filter(key: str):
    if not key.startswith(("radius:", "bbox:")):
        code, towns = _code_area(key)
        townships = {"terms": {spatial.TOWNSHIPS: towns}}
        if code is None:
            return townships
        return {
            "bool": {
                "should": [
                    townships,
                    {"term": {spatial.INFERRED_COUNTY: code}},
                ],
                "minimum_should_match": 1,
            }
        }
    area, whole, _ = drawn_area(key)
    shape = {
        "geo_shape": {spatial.FIELD: {"shape": area, "relation": "intersects"}}
    }
    return with_inferred_towns(shape, whole)


@lru_cache(maxsize=32)
def area_members(settings: Settings, key: str):
    bundle = sealed_bundle(settings)
    if key.startswith(("radius:", "bbox:")):
        return IndexClient(bundle, ()).area_members(area_filter(key))
    return code_area_members(bundle.condition_metadata, key)


def _code_area(key: str):
    if key.startswith("county:") or is_area_preference(key):
        code = key.split(":", 1)[1]
        if code not in spatial.areas():
            raise ValueError("unknown preferred area")
        return spatial.county_selection(key), spatial.townships((code,))
    return None, spatial.area_definition(key)[1]


def code_area_members(
    metadata_by_id: Mapping[str, Mapping[str, Any]], key: str
):
    county, towns = _code_area(key)
    codes = set(towns)
    return frozenset(
        key
        for key, metadata in metadata_by_id.items()
        if (county and county == metadata.get("inferred_county"))
        or not codes.isdisjoint(
            metadata.get("extent", spatial.UNKNOWN).get("codes", ())
        )
    )


def _result_rows(
    settings: Settings,
    fused: Sequence[RankedHit],
    branches: Mapping[str, Sequence[str]],
    documents: Mapping[str, Mapping[str, Any]],
    conditions: Mapping[str, Mapping[str, Any]],
    topic: str,
    checked: Mapping[str, Any],
):
    if not fused:
        return
    interval = checked.get("time")
    wanted_formats = set(checked.get("formats", (None, (), ()))[1])
    display_metadata = catalog_display_metadata(
        settings.bundle_path, settings.manifest_sha256
    )
    for hit in fused:
        document = documents[hit.id]
        display = display_metadata.get(hit.id)
        row = {
            **{k: mutable_json(document[k]) for k in METADATA_FIELDS},
            **card_fields(
                document,
                conditions[hit.id],
                display,
                wanted_formats=wanted_formats,
                interval=interval,
                topic=topic,
            ),
            "rank_fusion_score": hit.score,
            "searchers": [
                label
                for branch, label in SEARCHERS.items()
                if hit.id in branches.get(branch, ())
            ],
        }
        if display and (citation := card_citation(settings, hit.id, display)):
            row["citation"] = citation
        yield row


def retrieve_from_index(
    payload: Mapping[str, Any], settings: Settings, *, probe: bool = False
):
    """Retrieve fused candidates for one bounded request.

    ``alternates`` is optional: other forms of the query, such as its
    translation, that both branches also search with (see
    candidates.request_candidates).
    """
    if type(payload) is not dict or set(payload) - {
        "alternates",
        "exact_ids",
    } != {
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
    client = IndexClient(bundle, withdrawn | outside_choices(bundle, checked))
    if "time" in checked:
        client.title_periods = _title_periods(settings)
    if "exact_ids" in payload:
        client.exact_urls = _exact_urls(client, payload["exact_ids"])
    area_ids = None
    if place := checked.get("place"):
        client.area_filter = area_filter(place)
        client.map_area = is_map_area(place)
        area_ids = client.area_ids = area_members(settings, place)
    if added:
        ids = _supplemental_format_ids(settings)
        client.format_keys = {name: ids[name] for name in added}
    inspect_target(bundle, conditions, area_ids, withdrawn, queries)
    from .pipeline import retrieve_with_embedding

    fused, branches, vector_fallback = retrieve_with_embedding(
        client, queries, conditions, payload["top_k"], probe=probe
    )
    envelope = {
        "manifest_sha256": bundle.manifest_sha256,
        "query_sha256": hashlib.sha256(query.encode()).hexdigest(),
        "conditions": conditions,
        "ranking": RANKING,
        "results": list(
            _result_rows(
                settings,
                fused,
                branches,
                client.by_id,
                bundle.condition_metadata,
                query,
                checked,
            )
        ),
    }
    if vector_fallback:
        envelope["vector_fallback"] = True
    ValidatedSearch.from_report(
        query,
        envelope,
        conditions=conditions,
        manifest_sha256=settings.manifest_sha256,
        maximum=payload["top_k"],
    )
    return envelope

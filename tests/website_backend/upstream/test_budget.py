"""Check the byte limits for cards, labels and facets across servers."""

import json
from collections import Counter
from collections.abc import Sequence
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from urllib.parse import quote

import httpx

from depositarai.api.conversation.actions import EditConditions
from depositarai.api.conversation.wire.turn_replies import (
    MAX_TURN_RESPONSE_BYTES,
    TurnResponse,
    turn_response_budget,
)
from depositarai.api.conversation.wire.types import SearchState
from depositarai.api.retrieval import index as retrieval_index
from depositarai.api.retrieval.card_fields import (
    MAX_TURN_CITATION_BYTES,
    MAX_TURN_LANGUAGE_BYTES,
    MAX_TURN_PRESENTATION_BYTES,
    card_presentation_bytes,
)
from depositarai.api.retrieval.results import _card
from depositarai.api.shared.backend import MAX_WORKER_BYTES, LocalBackend
from depositarai.catalog.choices import CATALOG_FIELDS
from depositarai.reranker.contract import rank_scores
from depositarai.serialization import compact_json
from depositarai.website_backend.app import create_app
from depositarai.website_backend.upstream import Upstream, UpstreamError
from tests.support.asgi_client import ASGITestClient
from tests.support.dataset_fixtures import (
    ConversationFixture,
    ConversationHTTPFixture,
    condition_document,
    facet_bundle,
    formats,
    report,
    result,
)
from tests.support.web_support import (
    ORIGIN,
    SETTINGS,
    FakeUpstream,
    plain_search,
)

from .fixtures import TransportFixture


class TransportTests(TransportFixture):
    def test_chinese_turn_at_the_limit_and_one_byte_over(self):
        value = TurnResponse(
            status="degraded",
            message="氣候資料",
            state=SearchState(),
            search=plain_search(),
            revision="b" * 40,
        ).model_dump()
        card = {**_card(result(1, 1.0), 1), "condition_status": "not_checked"}
        value["search"].update(cards=[card], candidate_count=1)
        plain = compact_json(value)
        card["language"] = ["繁體中文"]
        card["presentation"] = {"missing_links": ["氣候觀測資料"]}
        raw = compact_json(value)
        limit = MAX_TURN_RESPONSE_BYTES + len(raw) - len(plain)
        self.assertEqual(turn_response_budget(value), limit)
        # JSON whitespace counts on the wire, even after validation.
        body = raw.ljust(limit)
        accepted = self.invoke(
            lambda _request: httpx.Response(200, content=body)
        )
        self.assertEqual(accepted, TurnResponse.model_validate(value))
        with self.assertRaises(UpstreamError) as caught:
            self.invoke(
                lambda _request: httpx.Response(200, content=body + b" ")
            )
        self.assertEqual(caught.exception.status, 503)

    def test_twenty_maximum_utf8_cards_fit_response_bound(
        self,
    ):
        value = self.search_response()
        template = value["search"]["cards"][0]
        prefix = "https://data.depositar.io/dataset/"
        slug_chars = 2048 - len(prefix) - len("/resource/") - 36
        wide = "\U0001f30d"
        # Escaped characters fill the link with a name of valid length.
        escaped = quote(wide)
        count, rest = divmod(slug_chars - 2, len(escaped))
        cards = []
        for index in range(1, 21):
            dataset_url = f"{prefix}{escaped * count}{'a' * rest}{index:02d}"
            resources = []
            for resource_index in range(1, 4):
                identifier = (
                    f"{index:08x}-1111-4111-8111-{resource_index:012x}"
                )
                resources.append(
                    {
                        "resource_id": identifier,
                        "name": wide * 160,
                        "format": "CSV",
                        "url": dataset_url + "/resource/" + identifier,
                        "columns": [wide * 128] * 16,
                        "excerpt": "",
                    }
                )
                self.assertEqual(len(resources[-1]["url"]), 2048)
            cards.append(
                {
                    **template,
                    "rank": index,
                    "dataset_id": f"{index:08x}-0000-4000-8000-000000000000",
                    "url": dataset_url,
                    "resource_context": resources,
                }
            )
        value["search"].update(
            cards=cards,
            candidate_count=20,
            condition_counts={
                "match": 0,
                "unknown": 20,
                "outside": 0,
                "not_checked": 0,
            },
        )
        raw = json.dumps(value, ensure_ascii=False, allow_nan=False).encode(
            "utf-8"
        )
        self.assertGreater(len(raw), 256 * 1024)
        self.assertLess(len(raw), MAX_TURN_RESPONSE_BYTES)
        result = self.invoke(lambda _request: httpx.Response(200, content=raw))
        self.assertEqual(result.model_dump(), value)

    def test_extreme_facets_fit_the_website_with_all_twenty_cards(self):
        selected = "🌍" * 512
        response, rows, counts = self.extreme_facet_response(selected)
        self.assertEqual(200, response.status_code)
        self.assertLess(len(response.content), MAX_TURN_RESPONSE_BYTES - 32768)
        result = self.invoke(
            lambda _request: httpx.Response(200, content=response.content)
        )
        search = result.search
        self.assertCountEqual(
            [row["dataset_id"] for row in rows],
            [card.dataset_id for card in search.cards],
        )
        self.assertEqual(
            list(range(1, 21)), [card.rank for card in search.cards]
        )
        for field, options in search.facets.items():
            self.assertGreater(len(options), 0)
            self.assertLessEqual(len(options), 32)
            self.assertEqual(
                sorted((o.count for o in options), reverse=True),
                [o.count for o in options],
            )
            for option in options:
                self.assertEqual(counts[field][option.value], option.count)
        self.assertIn(
            (selected, 0),
            [(o.value, o.count) for o in search.facets["data_type"]],
        )
        self.assertEqual(20, search.facets["data_type"][0].count)
        upstream = FakeUpstream()
        with (
            patch.object(upstream, "turn", return_value=result),
            ASGITestClient(create_app(SETTINGS, upstream)) as client,
        ):
            headers = {"Origin": ORIGIN}
            token = client.post(
                "/api/session", json={}, headers=headers
            ).json()["token"]
            visitor = client.post(
                "/api/turn",
                json={"query": "氣候", "version": 0, "top_k": 20},
                headers={**headers, "Authorization": "Bearer " + token},
            )
            self.assertEqual(200, visitor.status_code)
            self.assertEqual(
                len(visitor.json()["result"]["search"]["cards"]), 20
            )

    def test_compact_selected_facet_preserves_the_exact_website_choice(self):
        selected = "🌍" * 512
        response, _, _ = self.extreme_facet_response(selected, format_limit=6)
        self.assertEqual(200, response.status_code)
        self.assertLessEqual(len(response.content), MAX_TURN_RESPONSE_BYTES)
        wire = response.json()
        options = wire["search"]["facets"]["data_type"]
        self.assertEqual([{"selected": 0, "count": 0}], options)
        result = self.invoke(
            lambda _request: httpx.Response(200, content=response.content)
        )
        self.assertEqual(
            [3] * 20, [len(c.resource_context) for c in result.search.cards]
        )
        self.assertEqual(
            [{"value": selected, "count": 0}],
            [
                option.model_dump()
                for option in result.search.facets["data_type"]
            ],
        )
        options[0]["selected"] = 1
        with self.assertRaises(UpstreamError):
            self.invoke(lambda _request: httpx.Response(200, json=wire))

    def extreme_facet_response(self, selected: str, *, format_limit: int = 9):
        backend = ConversationFixture()
        conditions = {"data_type": formats(exclude=[selected])}
        backend.plan = {"kind": "refine", "topic": "氣候"}
        backend.retrieval = report("氣候", count=1, conditions=conditions)
        rows = backend.retrieval["results"]
        template = rows.pop()
        metadata = {}
        counts = {field: Counter() for field in CATALOG_FIELDS}
        for i in range(20):
            row = self.extreme_facet_row(template, i)
            row["resource_formats"] = row["resource_formats"][:format_limit]
            rows.append(row)
            values = row.pop("catalog_values")
            metadata[row["dataset_id"]] = values
            for field, labels in values.items():
                counts[field].update(labels)
        with (
            patch.object(
                EditConditions,
                "catalog_values",
                return_value={
                    **{field: set(values) for field, values in counts.items()},
                    "data_type": {*counts["data_type"], selected},
                },
            ),
            patch(
                "depositarai.api.shared.catalog.read_facet_bundle",
                return_value=facet_bundle(metadata),
            ),
        ):
            fixture = ConversationHTTPFixture(
                self, backend, rerank_enabled=False
            )
            self.assertEqual(200, fixture.ready().status_code)
            response = fixture.turn(
                query="找氣候資料",
                state={"topic": "氣候", **conditions},
                top_k=20,
            )
        return response, rows, counts

    def test_facets_preserve_each_card_that_fits_without_facets(self):
        backend = ConversationFixture()
        fixture = ConversationHTTPFixture(self, backend, rerank_enabled=False)
        backend.retrieval = report("氣候", count=1)
        rows = backend.retrieval["results"]
        template = rows.pop()
        metadata = {}
        for i in range(20):
            row = self.extreme_facet_row(template, i)
            metadata[row["dataset_id"]] = row.pop("catalog_values")
            rows.append(row)

        baseline = fixture.turn(query="找氣候資料", top_k=20)
        self.assertEqual(200, baseline.status_code)
        self.assertGreater(
            len(baseline.content), MAX_TURN_RESPONSE_BYTES - 32768
        )
        self.assertLessEqual(len(baseline.content), MAX_TURN_RESPONSE_BYTES)
        expected = self.invoke(
            lambda _request: httpx.Response(200, content=baseline.content)
        ).search.cards
        self.assertEqual(20, len(expected))

        with patch(
            "depositarai.api.shared.catalog.read_facet_bundle",
            return_value=facet_bundle(metadata),
        ):
            facet_fixture = ConversationHTTPFixture(
                self, backend, rerank_enabled=False
            )
            self.assertEqual(200, facet_fixture.ready().status_code)
            with_facets = facet_fixture.turn(query="找氣候資料", top_k=20)
        self.assertEqual(200, with_facets.status_code)
        actual = self.invoke(
            lambda _request: httpx.Response(200, content=with_facets.content)
        ).search.cards
        for old, new in zip(expected, actual, strict=True):
            with self.subTest(rank=old.rank):
                self.assertEqual(old, new)

    def test_embedding_failure_returns_keyword_cards_with_relevance_bands(
        self,
    ):
        rows = report("氣候", count=2)["results"]
        for row in rows:
            row.update(
                title="氣候觀測",
                organization_id="org-fixture",
                organization_title="測試機構",
                notes="",
            )
        documents = {row["dataset_id"]: row for row in rows}
        display = {
            "remarks": "以每月觀測值彙整",
            "resources": [
                {
                    "id": "climate-2021",
                    "name": "climate-2021.csv",
                    "description": "",
                    "url": "https://archive.example.test/climate-2021.csv",
                },
                {"id": "records", "name": "原始觀測紀錄", "description": ""},
            ],
        }
        bundle = SimpleNamespace(
            manifest_sha256="b" * 64,
            condition_metadata={
                key: condition_document() for key in documents
            },
        )

        class KeywordIndex(retrieval_index.IndexClient):
            by_id = documents

            def __init__(self):
                pass

            def retrieve(
                self,
                _query: str,
                _conditions: dict[str, Any],
                branch: str,
                _vector: Sequence[float] | None,
            ):
                if branch != "lexical":
                    raise AssertionError(
                        "vector lookup after embedding failure"
                    )
                return [(key, 1.0) for key in documents]

        class Worker(LocalBackend):
            def dispatch(self, operation: str, payload: dict[str, Any]):
                return retrieval_index.retrieve_from_index(
                    payload, fixture.settings
                )

        class Backend(ConversationFixture):
            async def call(
                self, operation: str, payload: dict[str, Any], timeout: float
            ):
                if operation == "retrieve":
                    return await Worker().call(operation, payload, timeout)
                if operation == "rerank":
                    return rank_scores([2.0, -8.0])
                return await super().call(operation, payload, timeout)

        with (
            patch.object(
                retrieval_index, "sealed_bundle", return_value=bundle
            ),
            patch.object(
                retrieval_index,
                "catalog_display_metadata",
                return_value=dict.fromkeys(documents, display),
            ),
            patch.object(
                retrieval_index, "IndexClient", return_value=KeywordIndex()
            ),
            patch.object(
                retrieval_index,
                "service_address",
                side_effect=OSError("embedding unavailable"),
            ) as resolve,
        ):
            fixture = ConversationHTTPFixture(self, Backend())
            response = fixture.turn(top_k=2)
        resolve.assert_called_once_with("filtered-embedding", 11434)
        self.assertEqual(200, response.status_code, response.text)
        search = self.browser_budget_response(fixture, response)["search"]
        self.assertEqual(["vector_recall_unavailable"], search["warnings"])
        self.assertEqual("applied", response.json()["search"]["rerank_status"])
        self.assertEqual(1, search["relevant_count"])
        self.assertEqual(
            list(documents), [c["dataset_id"] for c in search["cards"]]
        )
        first, second = (card["presentation"] for card in search["cards"])
        self.assertRegex(first["duplicate_key"], r"^[0-9a-f]{64}$")
        self.assertEqual(
            {
                "summary": {"source": "remarks", "text": "以每月觀測值彙整"},
                "filename_years": [2021],
                "missing_links": ["原始觀測紀錄"],
                "duplicate_key": first["duplicate_key"],
            },
            first,
        )
        self.assertEqual(first, second)

    def test_maximum_catalog_labels_fit_worker_api_and_website(self):
        template = report("氣候", count=1)["results"][0]
        rows = [self.extreme_facet_row(template, i) for i in range(20)]
        documents = {row["dataset_id"]: row for row in rows}
        metadata = {
            key: {
                **condition_document("2020", "2025"),
                **row["catalog_values"],
            }
            for key, row in documents.items()
        }
        bundle = SimpleNamespace(
            manifest_sha256="b" * 64, condition_metadata=metadata
        )
        hits = [
            SimpleNamespace(id=key, score=row["rank_fusion_score"])
            for key, row in documents.items()
        ]
        branches = dict.fromkeys(("lexical", "vector"), documents)
        display = {
            key: {
                "resources": [
                    {"id": "file", "name": "無連結來源", "description": ""}
                ]
                * 256,
                "citation": {"author": "𠀀" * 512, "version": "版" * 512},
            }
            for key in documents
        }
        envelopes = []

        class Worker(LocalBackend):
            def dispatch(self, operation: str, payload: dict[str, Any]):
                envelope = retrieval_index.retrieve_from_index(
                    payload, fixture.settings
                )
                envelopes.append(envelope)
                return envelope

        class Backend(ConversationFixture):
            async def call(
                self, operation: str, payload: dict[str, Any], timeout: float
            ):
                if operation == "retrieve":
                    return await Worker().call(operation, payload, timeout)
                return await super().call(operation, payload, timeout)

        with (
            patch.object(
                retrieval_index, "sealed_bundle", return_value=bundle
            ),
            patch.object(
                retrieval_index,
                "catalog_display_metadata",
                return_value=display,
            ),
            patch.object(
                retrieval_index,
                "IndexClient",
                return_value=SimpleNamespace(by_id=documents),
            ),
            patch(
                "depositarai.api.retrieval.pipeline.retrieve_with_embedding",
                return_value=(hits, branches, False),
            ),
            patch(
                "depositarai.api.shared.catalog.read_facet_bundle",
                return_value=facet_bundle(metadata),
            ),
        ):
            fixture = ConversationHTTPFixture(
                self, Backend(), rerank_enabled=False
            )
            self.assertEqual(200, fixture.ready().status_code)
            response = fixture.turn(top_k=20)
        (envelope,) = envelopes
        self.assertLessEqual(
            len(json.dumps(envelope, ensure_ascii=False).encode()),
            MAX_WORKER_BYTES,
        )
        self.assertTrue(
            all("catalog_values" not in r for r in envelope["results"])
        )
        self.assertEqual(200, response.status_code, response.text[:500])
        self.assertGreater(len(response.content), MAX_TURN_RESPONSE_BYTES)
        self.assertLessEqual(
            len(response.content),
            MAX_TURN_RESPONSE_BYTES
            + MAX_TURN_LANGUAGE_BYTES
            + MAX_TURN_CITATION_BYTES
            + sum(
                card_presentation_bytes(row["presentation"])
                for row in envelope["results"]
            ),
        )
        result = self.browser_budget_response(fixture, response)
        self.assertEqual("ok", result["status"])
        self.assertEqual(
            [display[key]["citation"] for key in documents],
            [card["citation"] for card in result["search"]["cards"]],
        )
        self.assertEqual(
            list(documents),
            [c["dataset_id"] for c in result["search"]["cards"]],
        )
        self.assertEqual(
            [3] * 20,
            [len(c["resource_context"]) for c in result["search"]["cards"]],
        )
        self.assertEqual(
            [metadata[key]["language"] for key in documents],
            [card["language"] for card in result["search"]["cards"]],
        )
        self.assertEqual(
            [["無連結來源"] * 256] * 20,
            [
                card["presentation"]["missing_links"]
                for card in result["search"]["cards"]
            ],
        )

    def browser_budget_response(
        self, fixture: ConversationHTTPFixture, response: httpx.Response
    ):
        settings = replace(SETTINGS, key_file=fixture.key_file)
        factory = httpx.AsyncClient
        with ASGITestClient(create_app(settings, Upstream(settings))) as web:
            headers = {"Origin": ORIGIN}
            opened = web.post("/api/session", json={}, headers=headers)
            self.assertEqual(200, opened.status_code, opened.text)
            headers["Authorization"] = "Bearer " + opened.json()["token"]
            transport = httpx.MockTransport(
                lambda _request: httpx.Response(200, content=response.content)
            )
            with patch(
                "depositarai.website_backend.upstream.httpx.AsyncClient",
                side_effect=lambda **kwargs: factory(
                    transport=transport, **kwargs
                ),
            ):
                reply = web.post(
                    "/api/turn",
                    json={"query": "找氣候資料", "version": 0, "top_k": 20},
                    headers=headers,
                )
        self.assertEqual(200, reply.status_code, reply.text[:500])
        self.assertLessEqual(
            len(reply.content),
            MAX_TURN_RESPONSE_BYTES
            + MAX_TURN_LANGUAGE_BYTES
            + MAX_TURN_PRESENTATION_BYTES
            + MAX_TURN_CITATION_BYTES,
        )
        return reply.json()["result"]

    def extreme_facet_row(self, template: dict[str, Any], i: int):
        prefix = "https://data.depositar.io/dataset/"
        length = 2048 - len(prefix) - len("/resource/") - 36
        suffix = f"{i:02d}"
        wide_chars, ascii_chars = divmod(length - len(suffix), 12)
        slug = "🌍" * wide_chars + "a" * ascii_chars + suffix
        url = prefix + quote(slug, safe="")
        wide = "🌊"
        values = {
            field: [wide * 505 + f"{i:03d}-{j:03d}" for j in range(count)]
            for field, count in (
                ("publisher", 1),
                ("data_type", 64),
                ("language", 32),
                ("licence", 2),
            )
        }
        values["data_type"][0] = "潮位"
        # Only a step of the catalog writes these values.
        values["file_access"] = ["available"]
        contexts = []
        for j in range(3):
            identifier = f"{i:08x}-1111-4111-8111-{j:012x}"
            contexts.append(
                {
                    "resource_id": identifier,
                    "name": wide * 160,
                    "format": "CSV",
                    "url": url + "/resource/" + identifier,
                    "columns": [wide * 128] * 16,
                    "excerpt": "",
                }
            )
        return {
            **template,
            "dataset_id": f"{i:08x}-0000-4000-8000-000000000000",
            "url": url,
            "name": slug,
            "title": wide * 512,
            "notes": wide * 2000,
            "organization_title": values["publisher"][0],
            "resource_formats": [wide * 126 + f"{n:02d}" for n in range(9)],
            "resource_count": 3,
            "resource_context": contexts,
            "rank_fusion_score": 1.0 / (i + 1),
            "catalog_values": values,
        }

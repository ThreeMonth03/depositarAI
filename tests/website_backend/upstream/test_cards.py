"""Check the card fields and notices accepted by the website."""

import asyncio
from pathlib import Path

import httpx

from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.wire.public_replies import MESSAGES
from depositarai.api.conversation.wire.turn_replies import TRACE_ONLY
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.api.shared.config import Settings
from depositarai.website_backend.upstream import UpstreamError
from tests.support.dataset_fixtures import PLAN, ConversationFixture
from tests.support.web_support import BrowserTurnResponse

from .fixtures import TransportFixture


class TransportTests(TransportFixture):
    def test_current_search_response_passes_the_website_boundary(self):
        value = self.search_response()
        self.assertTrue(
            {"answer", "planning_status", "clarification"}.isdisjoint(
                value["search"]
            )
        )
        result = self.invoke(lambda _request: httpx.Response(200, json=value))
        self.assertEqual(result.model_dump(), value)

    def test_unapplied_wording_notices_reach_the_browser_reply(self):
        backend = ConversationFixture()
        backend.plan = {
            **PLAN,
            "topic": "河川",
            "roles": {"台北市": "exclude", "英文資料": "include"},
        }
        engine = ConversationEngine(
            Settings(
                "a" * 40, "b" * 64, Path("/catalog"), Path("/unused"), True, 20
            ),
            backend,
        )
        produced = asyncio.run(
            engine.turn(
                TurnRequest(
                    query="請直接告訴我除了台北市以外的河川英文資料哪個比較好？"
                    "最好有測站資料"
                ),
                "website-notice-test",
            )
        )
        result = self.invoke(
            lambda _request: httpx.Response(200, json=produced.model_dump())
        )
        browser = BrowserTurnResponse.model_validate(
            result.model_dump(exclude=TRACE_ONLY)
        )
        self.assertEqual(
            [
                "未套用的條件：排除 台北市。"
                + MESSAGES["place_exclusion_unapplied"],
                "未套用的條件：偏好測站資料。"
                + MESSAGES["preference_unapplied"],
                MESSAGES["value_not_answered"],
            ],
            browser.notices,
        )
        self.assertEqual("河川", browser.state.topic)

    def test_dataset_coverage_passes_through_without_inferred_dates(self):
        for coverage in (
            {"start": "2020", "end": "2025", "status": "complete"},
            {"start": "2024-03", "end": "2024-03", "status": "complete"},
            {"start": "2020", "end": None, "status": "partial"},
            {"start": None, "end": "2025", "status": "partial"},
            {"start": None, "end": None, "status": "absent"},
            {"start": "not a date", "end": None, "status": "invalid"},
        ):
            coverage = {**coverage, "source": "metadata"}
            with self.subTest(coverage=coverage):
                value = self.search_response()
                value["state"]["time"] = {"start": "2024", "end": "2024"}
                value["search"]["cards"][0].update(
                    temporal_coverage=coverage, metadata_modified="2020-01-01"
                )
                result = self.invoke(
                    lambda _request: httpx.Response(200, json=value)
                )
                self.assertEqual(
                    result.model_dump()["search"]["cards"][0][
                        "temporal_coverage"
                    ],
                    coverage,
                )

    def test_title_coverage_passes_through_with_its_source(self):
        coverage = {
            "start": "2025-05",
            "end": "2025-05",
            "status": "complete",
            "source": "title",
        }
        value = self.search_response()
        value["search"]["cards"][0]["temporal_coverage"] = coverage
        result = self.invoke(lambda _request: httpx.Response(200, json=value))
        self.assertEqual(
            result.model_dump()["search"]["cards"][0]["temporal_coverage"],
            coverage,
        )

    def test_card_language_fields_pass_through_upstream(self):
        for language_fields in (
            {"language": ["zho"]},
            {"inferred_language": "zho"},
            {"language": ["eng", "nld"]},
            {},
        ):
            with self.subTest(language_fields=language_fields):
                value = self.search_response()
                value["search"]["cards"][0].update(language_fields)
                result = self.invoke(
                    lambda _request: httpx.Response(200, json=value)
                )
                self.assertEqual(value, result.model_dump())

    def test_website_preserves_cards_with_resource_context(self):
        for enriched in (False, True):
            with self.subTest(enriched=enriched):
                value = self.search_response()
                card = value["search"]["cards"][0]
                context = (
                    self.resource_context(card["url"]) if enriched else []
                )
                value["search"]["cards"][0]["resource_context"] = context
                result = self.invoke(
                    lambda _request: httpx.Response(200, json=value)
                )
                self.assertEqual(result.model_dump(), value)

    def test_missing_or_invalid_resource_context_rejects_upstream(self):
        dataset_url = self.search_response()["search"]["cards"][0]["url"]
        csv, pdf = self.resource_context(dataset_url)
        for context in (
            None,
            [csv, pdf, csv, pdf],
            [{**csv, "name": "x" * 161}],
            [{**csv, "columns": ["x" * 129]}],
            [{**csv, "columns": ["x"] * 33}],
            [{**csv, "columns": ["x" * 128] * 17}],
            [{**pdf, "excerpt": "x" * 321}],
            [{**csv, "excerpt": "prose in a CSV field"}],
            [{**pdf, "columns": ["not a PDF column"]}],
            [{**csv, "url": "https://untrusted.example/file.csv"}],
            [
                {
                    **csv,
                    "url": csv["url"].replace(
                        "/dataset/", "/dataset/another-"
                    ),
                }
            ],
            [{**csv, "resource_id": "not-a-resource-id"}],
            [{**csv, "extra": "not-in-the-contract"}],
        ):
            with self.subTest(context=context):
                value = self.search_response()
                card = value["search"]["cards"][0]
                if context is None:
                    del card["resource_context"]
                else:
                    card["resource_context"] = context
                with self.assertRaises(UpstreamError) as caught:
                    self.invoke(
                        lambda _request: httpx.Response(200, json=value)
                    )
                self.assertEqual(caught.exception.status, 503)

    def test_missing_or_inconsistent_dataset_coverage_rejects_upstream(self):
        for coverage in (
            None,
            {"start": None, "end": None, "status": "complete"},
            {"start": "2024", "end": "2024", "status": "partial"},
            {"start": "2024", "end": None, "status": "absent"},
            {"start": 2024, "end": None, "status": "partial"},
            {"start": "2024", "end": "2024", "status": "estimated"},
            {"start": "2024-13", "end": "2025", "status": "complete"},
            # A title's period is always complete; no other source exists.
            {
                "start": "2024",
                "end": None,
                "status": "partial",
                "source": "title",
            },
            {
                "start": "2024",
                "end": "2024",
                "status": "complete",
                "source": "file",
            },
            {
                "start": "2024",
                "end": "2024",
                "status": "complete",
                "source": None,
            },
        ):
            with self.subTest(coverage=coverage):
                value = self.search_response()
                card = value["search"]["cards"][0]
                if coverage is None:
                    del card["temporal_coverage"]
                else:
                    card["temporal_coverage"] = coverage
                with self.assertRaises(UpstreamError) as caught:
                    self.invoke(
                        lambda _request: httpx.Response(200, json=value)
                    )
                self.assertEqual(caught.exception.status, 503)

    def test_removed_search_fields_are_rejected_instead_of_ignored(self):
        value = self.search_response()
        for field, previous in (
            ("answer", {"status": "not_requested", "match": None}),
            ("planning_status", "ready"),
            ("clarification", None),
        ):
            with (
                self.subTest(field=field),
                self.assertRaises(UpstreamError) as caught,
            ):
                self.invoke(
                    lambda _request: httpx.Response(
                        200,
                        json={
                            **value,
                            "search": {**value["search"], field: previous},
                        },
                    )
                )
            self.assertEqual(caught.exception.status, 503)

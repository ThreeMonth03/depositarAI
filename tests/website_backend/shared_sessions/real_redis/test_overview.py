"""Check consumption and retirement of a pending overview."""

from unittest import mock

from depositarai.api.conversation.wire.turn_replies import TurnResponse
from tests.website_backend.shared_sessions.fixtures import (
    SharedSessionsFixture,
)


class SharedSessionsTests(SharedSessionsFixture):
    async def test_overview_is_consumed_once_and_bound_to_its_turn_catalog(
        self,
    ):
        token = await self.start(self.a)
        result = await self.turn(self.a, token, 0)
        self.assertEqual(result.status_code, 200, result.text)
        stale = await self.b.post(
            "/api/overview", json={"version": 2}, headers=self.bearer(token)
        )
        self.problem(stale, 409, "overview_unavailable")
        self.upstream_b.catalog = "c" * 64
        for site, status, code in (
            (self.b, 503, "upstream_unavailable"),
            (self.a, 409, "overview_unavailable"),
        ):
            response = await site.post(
                "/api/overview",
                json={"version": 1},
                headers=self.bearer(token),
            )
            self.problem(response, status, code)
        self.assertEqual(self.upstream_a.overviews, [])
        self.assertEqual(
            self.upstream_b.overviews,
            [
                {
                    "query": "河川水質",
                    "catalog_manifest_sha256": "b" * 64,
                    "dataset_ids": ["00000000-0000-4000-8000-000000000001"],
                }
            ],
        )

    async def test_catalog_turn_retires_the_previous_overview(self):
        self.upstream_a.results.cards[0].condition_status = "match"
        for consume in (False, True):
            with self.subTest(consume=consume):
                token = await self.start(self.a)
                first = await self.turn(self.a, token, 0)
                self.assertEqual(200, first.status_code, first.text)
                if consume:
                    response = await self.b.post(
                        "/api/overview",
                        json={"version": 1},
                        headers=self.bearer(token),
                    )
                    self.assertEqual(200, response.status_code, response.text)
                    self.assertEqual(
                        [1], self.upstream_b.overviews[-1]["confirmed_sources"]
                    )

                state = (await self.store_a.read(token, None)).state
                followup = TurnResponse(
                    status="clarification_required",
                    reason="catalog_reference",
                    message="Which dataset do you mean?",
                    state=state,
                    revision="b" * 40,
                )
                with mock.patch.object(
                    self.upstream_b, "turn", return_value=followup
                ):
                    second = await self.turn(self.b, token, 1)
                self.assertEqual(200, second.status_code, second.text)
                saved = await self.store_a.read(token, None)
                self.assertEqual(2, saved.version)
                self.assertIsNone(saved.overview)
                self.assertIsNone(saved.overview_version)

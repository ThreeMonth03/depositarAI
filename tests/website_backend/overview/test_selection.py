"""Check which cards and publishers supply a summary and their ranks."""

from depositarai.api.conversation.wire.public_replies import OverviewResponse
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from tests.support.dataset_fixtures import IDS, ConversationHTTPFixture

from .browser import OverviewFixture
from .fixtures import ScoredFixture


class WebOverviewTests(OverviewFixture):
    def test_publisher_cap_keeps_confirmed_sources_and_browser_card_ranks(
        self,
    ):
        search = self.result.search
        search.cards = [
            card.model_copy(
                update={
                    "organization_id": "shared" if i < 3 else f"publisher-{i}",
                    "organization_title": f"Display name {i}",
                    "condition_status": "unknown" if i == 3 else "match",
                }
            )
            for i, card in enumerate(search.cards)
        ]
        search.relevant_count = len(search.cards)
        for version, (locale, query, text) in enumerate(
            (
                ("en", "Find coastal surveys", "Records include CSV."),
                ("zh-TW", "尋找沿岸調查", "調查提供 CSV。"),
            )
        ):
            with self.subTest(locale=locale):
                self.upstream.sentences = OverviewResponse(
                    status="ok",
                    revision="b" * 40,
                    sentences=[{"text": text, "sources": [1, 3, 4]}],
                )
                turn = self.turn(version=version, query=query)
                self.assertEqual(200, turn.status_code)
                self.assertNotIn(
                    "organization_id",
                    turn.json()["result"]["search"]["cards"][0],
                )
                response = self.client.post(
                    "/api/overview",
                    json={"version": version + 1, "locale": locale},
                    headers=self.headers,
                )
                self.assertEqual(200, response.status_code, response.text)
                request = self.upstream.overviews[-1]
                self.assertEqual(
                    [IDS[i] for i in (0, 1, 4, 3)], request["dataset_ids"]
                )
                self.assertEqual([1, 2, 3], request["confirmed_sources"])
                self.assertEqual(
                    [{"text": text, "sources": [1, 4, 5]}],
                    response.json()["overview"]["sentences"],
                )

    def test_publisher_cap_prefers_confirmed_records(self):
        search = self.result.search
        for version, (statuses, expected, confirmed) in enumerate(
            (
                (("unknown", "unknown", "match"), (2, 0), [1]),
                (("unknown", "match", "match"), (1, 2), [1, 2]),
            )
        ):
            with self.subTest(statuses=statuses):
                search.cards = [
                    card.model_copy(
                        update={
                            "organization_id": "shared",
                            "condition_status": status,
                        }
                    )
                    for card, status in zip(
                        search.cards, statuses, strict=False
                    )
                ]
                search.relevant_count = len(search.cards)
                self.upstream.sentences = OverviewResponse(
                    status="ok",
                    revision="b" * 40,
                    sentences=[{"text": "Surveys.", "sources": confirmed}],
                )
                self.assertEqual(
                    200, self.turn(version, "Coastal surveys").status_code
                )
                self.assertEqual(200, self.overview(version + 1).status_code)
                request = self.upstream.overviews[-1]
                self.assertEqual(
                    [IDS[i] for i in expected], request["dataset_ids"]
                )
                self.assertEqual(confirmed, request["confirmed_sources"])

    def test_overview_refills_from_relevant_publishers_after_rank_five(self):
        search = self.result.search
        ids = [*IDS, "00000000-0000-0000-0000-000000000008"]
        search.cards = [
            search.cards[0].model_copy(
                update={
                    "rank": i + 1,
                    "dataset_id": identifier,
                    "organization_id": "shared" if i < 5 else None,
                    "organization_title": "" if i < 5 else f"Catalog {i}",
                }
            )
            for i, identifier in enumerate(ids)
        ]
        search.rerank_scores = None
        for version, (query, count, expected) in enumerate(
            (
                ("Coastal surveys", 8, [1, 2, 6, 7, 8]),
                ("沿岸調查", 6, [1, 2, 6]),
            )
        ):
            with self.subTest(query=query):
                search.relevant_count = count
                self.upstream.sentences = OverviewResponse(
                    status="ok",
                    revision="b" * 40,
                    sentences=[{"text": query + ".", "sources": [3]}],
                )
                self.assertEqual(200, self.turn(version, query).status_code)
                reply = self.overview(version + 1)
                self.assertEqual(200, reply.status_code, reply.text)
                self.assertEqual(
                    [6], reply.json()["overview"]["sentences"][0]["sources"]
                )
                self.assertEqual(
                    [ids[i - 1] for i in expected],
                    self.upstream.overviews[-1]["dataset_ids"],
                )

    def test_folded_copies_come_last_among_relevant_and_weaker_cards(self):
        search = self.result.search
        ids = [*IDS, "00000000-0000-0000-0000-000000000008"]
        search.cards = [
            search.cards[0].model_copy(
                update={
                    "rank": rank,
                    "dataset_id": identifier,
                    "presentation": key and {"duplicate_key": key * 64},
                }
            )
            for rank, (identifier, key) in enumerate(
                zip(ids, ("a", "a", None, "b", "a", "b", None, "c")), 1
            )
        ]
        search.rerank_scores = None
        for version, (relevant, expected) in enumerate(
            (
                (3, (1, 3, 2, 4, 7, 8, 5, 6)),
                (0, (1, 3, 4, 7, 8, 2, 5, 6)),
                (None, (1, 3, 4, 7, 8, 2, 5, 6)),
            )
        ):
            with self.subTest(relevant=relevant):
                search.relevant_count = relevant
                reply = self.turn(version, "Coastal surveys")
                self.assertEqual(200, reply.status_code, reply.text)
                cards = reply.json()["result"]["search"]["cards"]
                self.assertEqual(
                    [ids[rank - 1] for rank in expected],
                    [card["dataset_id"] for card in cards],
                )
                self.assertEqual(
                    [*range(1, 9)], [card["rank"] for card in cards]
                )

    def test_private_publisher_ids_are_negotiated_and_empty_ids_are_omitted(
        self,
    ):
        api = ConversationHTTPFixture(self, ScoredFixture())
        for query, compatible in (
            ("Coastal surveys", False),
            ("沿岸調查", True),
        ):
            with self.subTest(query=query):
                if compatible:
                    api.headers["X-Depositar-Overview-Publishers"] = "1"
                reply = api.turn(query=query)
                self.assertEqual(200, reply.status_code, reply.text)
                raw = reply.json()
                card = raw["search"]["cards"][0]
                self.assertEqual(compatible, "organization_id" in card)
                card["organization_id"] = ""
                decoded = TurnResponse.model_validate(raw).model_dump()
                self.assertNotIn(
                    "organization_id", decoded["search"]["cards"][0]
                )

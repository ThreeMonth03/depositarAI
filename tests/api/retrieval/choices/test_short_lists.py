"""Check additional matches when a page has room for few cards."""

import asyncio
from unittest.mock import patch

from depositarai.api.conversation.execute import search
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.catalog.errors import BundleError
from tests.api.retrieval.fixtures.choices import SuggestionCase
from tests.support.dataset_fixtures import formats
from tests.support.sealed_catalog_fixture import _record


class FilterSuggestionTests(SuggestionCase):
    def test_a_failed_suggestion_keeps_the_ranked_list(self):
        self.publish(
            {
                "current": {
                    "title": "Nova 5.0 translations",
                    "start_time": "2020",
                    "end_time": "2020",
                },
                "old": {
                    "title": "Nova 4.2 translations",
                    "start_time": "2019",
                    "end_time": "2019",
                },
            }
        )
        self.backend.plan = {
            "kind": "new_search",
            "topic": "Nova translations",
        }
        request = TurnRequest(
            query="Find Nova 5.0 translations for 2020. Exclude 4.x builds."
        )
        # Only the read for the suggestions fails, after the search.
        for error in (BundleError, OSError):
            with (
                self.subTest(error=error),
                patch.object(search, "sealed_bundle", side_effect=error),
            ):
                reply = asyncio.run(self.engine.turn(request, "test"))
                self.assertEqual("ok", reply.status)
                assert reply.search is not None
                (card,) = reply.search.cards
                self.assertEqual("Nova 5.0 translations", card.title)
                self.assertIsNone(reply.search.filter_suggestions)

    def test_short_list_checks_both_spellings_of_a_label(self):
        self.publish(
            {
                "one": {"title": "台北"},
                "two": {"title": "臺北", "organization": None},
            }
        )
        state = {"topic": "台北", "publisher": formats(["研究室"])}
        (offer,) = self.search(state)["filter_suggestions"]
        self.assertEqual("publisher_include", offer["group"])
        self.assertEqual(1, offer["count"])
        self.assertEqual("臺北", offer["example"]["title"])

    def test_short_list_ignores_unknown_years_in_the_gain(self):
        self.publish(
            {
                "shown": {
                    "title": "Water",
                    "start_time": "2022",
                    "end_time": "2022",
                },
                "unknown": {"title": "Water"},
                "outside": {
                    "title": "Water",
                    "start_time": "2019",
                    "end_time": "2019",
                },
            }
        )
        state = {"topic": "water", "time": {"start": "2022", "end": "2022"}}
        (offer,) = self.search(state, top_k=1)["filter_suggestions"]
        self.assertEqual(("time", 1), (offer["group"], offer["count"]))
        self.assertTrue(offer["example"]["url"].endswith("/outside"))

    def test_short_list_offers_only_the_two_largest_gains(self):
        topic = {"title": "Rain", "start_time": "2022", "end_time": "2022"}
        file = _record(1, "a")["resources"][0]
        pdf = {**file, "format": "PDF", "mimetype": "application/pdf"}
        changes = [
            {},
            {"start_time": "2019", "end_time": "2019"},
            *[{"organization": None}] * 2,
            *[{"resources": [pdf]}] * 3,
        ]
        self.publish(
            {f"row-{n}": {**topic, **new} for n, new in enumerate(changes)}
        )
        state = {
            "topic": "rain",
            "publisher": formats(["研究室"]),
            "time": {"start": "2022", "end": "2022"},
            "formats": formats(["CSV"]),
        }
        search = self.search(state)
        self.assertEqual(1, len(search["cards"]))
        self.assertEqual(
            [("formats_include", 3), ("publisher_include", 2)],
            [(o["group"], o["count"]) for o in search["filter_suggestions"]],
        )

    def test_short_lists_count_only_new_matches_across_the_catalog(self):
        self.publish(
            {
                "one": {"title": "Typhoons"},
                "two": {"title": "Typhoons"},
                "three": {"title": "Typhoons"},
                **{
                    f"row-{i}": {"title": "Typhoons", "organization": None}
                    for i in range(21)
                },
            }
        )
        state = {"topic": "typhoons", "publisher": formats(["研究室"])}
        for size in (1, 2, 3):
            self.requests.clear()
            search = self.search(state, top_k=size)
            self.assertEqual(size, len(search["cards"]))
            self.assertEqual(3, len(self.requests))
            (offer,) = search["filter_suggestions"]
            self.assertEqual(21, offer["count"])
            self.assertTrue(offer["example"]["url"].endswith("/row-0"))
            ids = self.requests[-1]["query"]["bool"]["filter"][-1]
            self.assertEqual(3, len(ids["ids"]["values"]))
            for card in search["cards"]:
                self.assertNotIn(card["dataset_id"], ids["ids"]["values"])
        self.requests.clear()
        search = self.search(
            {"topic": "typhoons", "formats": formats(exclude=["PDF"])},
            top_k=4,
        )
        self.assertEqual(4, len(search["cards"]))
        self.assertNotIn("filter_suggestions", search)
        self.assertEqual(2, len(self.requests))

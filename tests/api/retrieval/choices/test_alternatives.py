"""Check language variants and alternatives from the search results."""

import asyncio
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID

from depositarai.api.conversation import cues
from depositarai.api.retrieval.candidates import SearchHints
from depositarai.api.retrieval.schemas import RetrievalRequest
from depositarai.eligibility import MAX_DATASETS
from tests.api.retrieval.fixtures.choices import SuggestionCase
from tests.support.dataset_fixtures import formats


class AlternativeTests(SuggestionCase):
    def test_punctuation_between_han_characters_survives_worker_checks(self):
        self.publish({"river": {"title": "河川水質"}})
        for query, translation in (("水-質", None), ("water", "水-質")):
            with self.subTest(query=query):
                request = RetrievalRequest(query=query, query_zh=translation)
                response = asyncio.run(
                    self.engine.search.search(request, "test")
                )
                self.assertEqual("ok", response["status"])
                [card] = response["cards"]
                self.assertEqual("河川水質", card["title"])

    def test_joined_hangul_survives_worker_checks(self):
        self.publish({"river": {"title": "가"}})
        request = RetrievalRequest(query="ㄱ\u200dㅏ")
        response = asyncio.run(self.engine.search.search(request, "test"))
        self.assertEqual("ok", response["status"])
        [card] = response["cards"]
        self.assertEqual("가", card["title"])

    def test_excluded_versions_cannot_supply_alternatives(self):
        def dataset(name, title):
            return {
                "title": title,
                "organization": {"title": name, "id": name, "name": name},
            }

        self.publish(
            {
                "one": dataset("bay", "Nova 5.0 translations"),
                "two": dataset("hill", "Nova 4.2 translations"),
                "three": dataset("city", "Nova 5.0 translations"),
            }
        )
        request = RetrievalRequest(
            query="Nova translations",
            conditions={"publisher": formats(["bay"])},
        )
        exclude = cues.version_exclusion("Find Nova 5.0 docs, not 4.x builds")
        reply = asyncio.run(
            self.engine.search.search(
                request, "a" * 32, hints=SearchHints(exclude_version=exclude)
            )
        )
        self.assertEqual(["city"], reply["alternatives"]["publisher"])

    def test_extra_words_do_not_shorten_the_list_of_other_publishers(self):
        self.publish(
            {
                "one": {"title": "Typhoons"},
                "two": {
                    "title": "Typhoons",
                    "organization": {"title": "Bay", "id": "b", "name": "b"},
                },
            }
        )
        reply = self.search(
            {"topic": "typhoons", "publisher": formats(["Bay"])},
            retrieval_text={"query": "typhoons", "search_words": "wind"},
        )
        self.assertEqual(["研究室"], reply["alternatives"]["publisher"])

    def test_a_second_publisher_costs_no_further_index_request(self):
        def dataset(name, title):
            return {
                "title": title,
                "organization": {"title": name, "id": name, "name": name},
            }

        self.publish(
            {
                "one": dataset("bay", "Rain"),
                "two": dataset("hill", "Rain"),
                "three": dataset("city", "Sun"),
            }
        )
        request = RetrievalRequest(
            query="Rain", conditions={"publisher": formats(["bay"])}
        )
        reply = asyncio.run(self.engine.search.search(request, "a" * 32))
        self.assertEqual(2, len(self.requests))
        operations = [op for op, _, _ in self.backend.calls]
        self.assertEqual(
            ["retrieve", "condition_states", "rerank"], operations
        )
        self.assertEqual(
            [{"value": "bay", "count": 1}], reply["facets"]["publisher"]
        )
        self.assertEqual(["hill"], reply["alternatives"]["publisher"])

    def test_excluded_versions_cannot_supply_removal_examples(self):
        self.publish(
            {
                "old": {"title": "Nova 4.2 translations", "language": ["eng"]},
                "new": {"title": "Nova 5.0 translations", "language": ["eng"]},
            }
        )
        # A long list of withdrawals leaves room for the excluded version.
        withdrawn = {str(UUID(int=n << 90)) for n in range(MAX_DATASETS)}
        with patch(
            "depositarai.api.conversation.execute.search.withdrawals",
            return_value=SimpleNamespace(ids=withdrawn),
        ):
            reply = self.search(
                {"topic": "Nova translations", "language": formats(["zho"])},
                previous_message="Find Nova 5.0 translations, not 4.x builds",
            )
        self.assertEqual([], reply["cards"])
        (offer,) = reply["filter_suggestions"]
        self.assertEqual(1, offer["count"])
        self.assertEqual("Nova 5.0 translations", offer["example"]["title"])

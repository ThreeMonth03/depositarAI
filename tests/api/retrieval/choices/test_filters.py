"""Check how choices and conditions exclude known misses before ranking."""

from unittest.mock import patch

from tests.api.retrieval.fixtures.choices import MAP, SuggestionCase
from tests.support.dataset_fixtures import formats
from tests.support.sealed_catalog_fixture import _record


class FilterSuggestionTests(SuggestionCase):
    def test_each_condition_only_removes_proven_misses_before_ranking(self):
        inside = {
            "start_time": "2020",
            "end_time": "2020",
            "spatial": {"type": "Point", "coordinates": [121.5, 24.5]},
            "language": ["eng"],
        }
        self.publish(
            {
                "first": inside,
                "outside": {
                    "start_time": "2017",
                    "end_time": "2017",
                    "spatial": {"type": "Point", "coordinates": [130, 24.5]},
                    "language": ["zho"],
                    "organization": {
                        "id": "bay",
                        "name": "bay",
                        "title": "Bay",
                    },
                    "license_id": "cc-zero",
                    "license_title": "CC0",
                    "resources": [
                        {"format": "PDF", "url": "https://example.org/a.pdf"}
                    ],
                },
                "second": inside,
                "unknown": {
                    "organization": None,
                    "license_id": "notspecified",
                    "license_title": "",
                    "resources": [{"name": "readings", "format": ""}],
                },
            }
        )
        ranker = self.engine.search.reranker
        with patch.object(
            ranker, "rerank_candidates", wraps=ranker.rerank_candidates
        ) as rank:
            state = {"topic": "water"}
            baseline = self.search(state)["cards"]
            keys = [card["dataset_id"] for card in baseline]
            self.assertEqual([_record(n, "")["id"] for n in range(1, 5)], keys)
            # The last record has no publisher and is known to have no
            # downloadable file. Its other facts are unconfirmed.
            for field, value, last in (
                ("formats", formats(["CSV"]), "unknown"),
                ("time", {"start": "2020", "end": "2020"}, "unknown"),
                ("place", MAP, "unknown"),
                ("publisher", formats(["研究室"]), "outside"),
                ("licence", formats(["cc-by"]), "unknown"),
                ("language", formats(["eng"]), "unknown"),
                ("file_access", formats(["none"]), "match"),
            ):
                with self.subTest(field):
                    self.requests.clear()
                    cards = self.search({**state, field: value})["cards"]
                    if field == "place":
                        lookups = [
                            b for b in self.requests if b["_source"] is False
                        ]
                        self.assertEqual(1, len(lookups))
                    expected = [keys[0], keys[2]]
                    statuses = ["match", "match"]
                    if last != "outside":
                        expected.append(keys[3])
                        statuses.append(last)
                    rows = rank.call_args.args[1].rows
                    # Map recall reads the unlocated rows first, then the
                    # in-area list. Both lists preserve their own order.
                    before_rank = (
                        expected[-1:] + expected[:-1]
                        if field == "place"
                        else expected
                    )
                    self.assertEqual(
                        before_rank, [r["dataset_id"] for r in rows]
                    )
                    self.assertEqual(
                        expected, [c["dataset_id"] for c in cards]
                    )
                    self.assertEqual(
                        statuses,
                        [card["condition_status"] for card in cards],
                    )
                    self.assertEqual(
                        [{field: c["condition_status"]} for c in cards],
                        [c["condition_parts"] for c in cards],
                    )

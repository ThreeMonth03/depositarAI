"""Check which datasets can illustrate a suggested change."""

from depositarai.api.retrieval import retrieval_backend
from tests.api.retrieval.fixtures.choices import SuggestionCase
from tests.support.dataset_fixtures import condition_document, formats, result
from tests.support.sealed_catalog_fixture import _record


class FilterSuggestionTests(SuggestionCase):
    def test_an_example_at_sea_has_an_area_without_a_county(self):
        sea = {"type": "Point", "coordinates": [120, 23]}
        self.publish({"sea": {"title": "Water", "spatial": sea}})
        (offer,) = self.search({"topic": "water", "place": "county:63000"})[
            "filter_suggestions"
        ]
        self.assertEqual("place", offer["group"])
        self.assertEqual([], offer["example"]["coverage_counties"])

    def test_examples_follow_topic_rank_and_require_one_proven_miss(self):
        pdf = {
            **_record(1, "one")["resources"][0],
            "format": "PDF",
            "name": "Report",
            "mimetype": "application/pdf",
        }
        years = {"start_time": "2019", "end_time": "2021"}
        self.publish(
            {
                "both": {
                    "title": "Water both",
                    "resources": [pdf],
                    **years,
                },
                "first": {
                    "title": "Water first",
                    "resources": [pdf],
                    "start_time": "2022",
                    "end_time": "2023",
                },
                "late": {"title": "Water late", **years},
                "second": {
                    "title": "Water second",
                    "resources": [pdf],
                    "start_time": "2022",
                    "end_time": "2023",
                },
            }
        )
        search = self.search(
            {
                "topic": "water",
                "formats": formats(["CSV"]),
                "time": {"start": "2022", "end": "2022"},
            }
        )
        self.assertEqual([], search["cards"])
        first, late = search["filter_suggestions"]
        self.assertEqual(
            ("formats_include", 2), (first["group"], first["count"])
        )
        self.assertEqual(("time", 1), (late["group"], late["count"]))
        example = first["example"]
        self.assertEqual("Water first", example["title"])
        self.assertEqual(_record(2, "first")["id"], example["dataset_id"])
        self.assertTrue(example["url"].endswith("/dataset/first"))
        self.assertEqual(["PDF"], example["resource_formats"])
        self.assertEqual({"id": "cc-by"}, example["licence"])
        self.assertEqual("2019", late["example"]["temporal_coverage"]["start"])
        self.assertEqual("2021", late["example"]["temporal_coverage"]["end"])
        self.assertEqual(3, len(self.requests))
        self.assertFalse(any(op == "rerank" for op, *_ in self.backend.calls))

    def test_unconfirmed_year_cannot_supply_a_format_example(self):
        self.publish(
            {
                "unknown": {"title": "Water"},
                "confirmed": {
                    "title": "Water",
                    "start_time": "2022",
                    "end_time": "2022",
                },
            }
        )
        state = {
            "topic": "water",
            "formats": formats(["PDF"]),
            "time": {"start": "2022", "end": "2022"},
        }
        (offer,) = self.search(state)["filter_suggestions"]
        self.assertEqual(1, offer["count"])
        self.assertTrue(offer["example"]["url"].endswith("/confirmed"))

    def test_unknown_year_cannot_explain_a_format_miss(self):
        self.publish({"one": {"title": "Water"}})
        state = {
            "topic": "water",
            "formats": formats(["PDF"]),
            "time": {"start": "2022", "end": "2022"},
        }
        (offer,) = self.search(state)["filter_suggestions"]
        self.assertEqual(("all", 1), (offer["group"], offer["count"]))
        self.assertEqual("Water", offer["example"]["title"])
        del state["formats"]
        self.assertEqual([], self.search(state)["filter_suggestions"])

    def test_a_shown_dataset_cannot_illustrate_an_additional_match(self):
        self.publish({"one": {"title": "Water"}})
        bundle = self.engine.search.facets.bundle
        reply = self.backend.worker.dispatch(
            "filter_suggestions",
            {
                "topic": "water",
                "translation": None,
                "conditions": {"formats": formats(["PDF"])},
                "withdrawn": [],
                "shown": list(bundle.by_id),
            },
        )
        self.assertEqual([], reply["suggestions"])


def test_removal_example_uses_the_confirmed_format():
    doc = result(1, 1.0)
    doc["resource_formats"] = ["XLSX"]
    meta = condition_document()
    meta["resource_evidence"] = [
        {
            "declared": "CSV",
            "extensions": ["xlsx"],
            "content": "CSV",
            "link": None,
        }
    ]
    example = retrieval_backend._example("time", doc, meta)
    assert example["resource_formats"] == ["CSV"]

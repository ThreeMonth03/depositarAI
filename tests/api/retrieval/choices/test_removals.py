"""Check which conditions can be removed and how many datasets that adds."""

from tests.api.retrieval.fixtures.choices import SuggestionCase
from tests.support.dataset_fixtures import formats
from tests.support.sealed_catalog_fixture import _record


class FilterSuggestionTests(SuggestionCase):
    def test_all_helpful_removals_and_no_guess_for_a_missing_subject(self):
        linked = _record(1, "one")["resources"][0]
        linked["url"] = "https://example.org/a.csv"
        topic = {"title": "Typhoons", "language": ["eng"]}
        self.publish(
            {
                "a": {**topic, "organization": None, "resources": [linked]},
                "b": {**topic, "organization": None, "resources": [linked]},
                "c": {**topic, "resources": []},
                "d": {**topic, "resources": []},
                "e": {**topic, "resources": []},
                "f": {**topic, "language": ["zho"], "resources": [linked]},
            }
        )
        state = {
            "topic": "typhoons",
            "publisher": formats(["研究室"]),
            "file_access": formats(["available"]),
            "language": formats(["eng"]),
        }
        access, publisher, language = self.search(state)["filter_suggestions"]
        self.assertEqual("file_access_include", access["group"])
        self.assertEqual(3, access["count"])
        self.assertEqual(["none"], access["example"]["values"])
        self.assertEqual(2, publisher["count"])
        self.assertTrue(publisher["example"]["url"].endswith("/a"))
        self.assertEqual(1, language["count"])
        self.assertEqual(["zho"], language["example"]["values"])
        state["topic"] = "rainfall"
        self.assertEqual([], self.search(state)["filter_suggestions"])

    def test_four_largest_counts_in_one_request(self):
        topic = {
            "title": "Rain",
            "language": ["eng"],
            "start_time": "2022",
            "end_time": "2022",
        }
        changes = [
            {"organization": None},
            {"language": ["zho"]},
            {"start_time": "2020", "end_time": "2020"},
            {"license_id": "other"},
            {
                "resources": [
                    {
                        **_record(1, "a")["resources"][0],
                        "format": "PDF",
                        "mimetype": "application/pdf",
                    }
                ]
            },
        ]
        self.publish(
            {
                f"row-{n}-{i}": {**topic, **change}
                for n, change in enumerate(changes, 1)
                for i in range(n)
            }
        )
        state = {
            "topic": "rain",
            "publisher": formats(["研究室"]),
            "language": formats(["eng"]),
            "time": {"start": "2022", "end": "2022"},
            "licence": formats(["cc-by"]),
            "formats": formats(["CSV"]),
        }
        offers = self.search(state)["filter_suggestions"]
        self.assertEqual(
            [
                ("formats_include", 5),
                ("licence_include", 4),
                ("time", 3),
                ("language_include", 2),
            ],
            [(item["group"], item["count"]) for item in offers],
        )
        self.assertEqual(3, len(self.requests))
        self.assertNotIn("aggs", self.requests[-1])
        self.assertEqual(4, sum("example" in item for item in offers))
        ids = self.requests[-1]["query"]["bool"]["filter"][-1]["ids"]["values"]
        self.assertEqual(11, len(ids))
        self.assertEqual(11, len(set(ids)))
        self.assertNotIn(_record(1, "a")["id"], ids)

    def test_count_exceeds_the_twenty_hit_window(self):
        records = {
            f"row-{n}": {"title": "Typhoons", "resources": []}
            for n in range(21)
        }
        self.publish(records)
        state = {"topic": "typhoons", "file_access": formats(["available"])}
        search = self.search(state)
        self.assertEqual([], search["cards"])
        (suggestion,) = search["filter_suggestions"]
        self.assertEqual("file_access_include", suggestion["group"])
        self.assertEqual(21, suggestion["count"])
        self.assertEqual(["none"], suggestion["example"]["values"])
        self.assertEqual(3, len(self.requests))
        self.assertNotIn("aggs", self.requests[-1])
        self.assertFalse(any(op == "rerank" for op, *_ in self.backend.calls))
        self.requests.clear()
        search = self.search({"topic": "typhoons"})
        self.assertNotIn("filter_suggestions", search)
        self.assertEqual(2, len(self.requests))

    def test_only_one_side_of_a_group_can_be_removed(self):
        resource = _record(1, "a")["resources"][0]
        pdf = {
            **resource,
            "id": "pdf",
            "format": "PDF",
            "mimetype": "application/pdf",
        }
        self.publish(
            {
                "csv": {"title": "Typhoons"},
                "pdf": {"title": "Typhoons", "resources": [pdf]},
                "unrelated": {"title": "Typhoon", "notes": "Typhoons"},
            }
        )
        state = {
            "topic": "typhoons",
            "formats": formats(["CSV", "JSON"], "all", ["PDF"]),
        }
        (suggestion,) = self.search(state)["filter_suggestions"]
        self.assertEqual("formats_include", suggestion["group"])
        self.assertEqual(2, suggestion["count"])
        self.assertEqual(["CSV"], suggestion["example"]["resource_formats"])
        state["formats"] = formats(exclude=["CSV"])
        (offer,) = self.search(state)["filter_suggestions"]
        self.assertEqual(
            ("formats_exclude", 2), (offer["group"], offer["count"])
        )
        self.assertEqual(["CSV"], offer["example"]["resource_formats"])
        state["formats"] = formats(["JSON"], exclude=["PDF"])
        state["publisher"] = formats(["別處"])
        (offer,) = self.search(state)["filter_suggestions"]
        self.assertEqual(("all", 3), (offer["group"], offer["count"]))
        self.assertTrue(offer["example"]["url"].endswith("/csv"))

    def test_translated_topic_and_excluded_side(self):
        resource = _record(1, "a")["resources"][0]
        pdf = {
            **resource,
            "id": "pdf",
            "format": "PDF",
            "mimetype": "application/pdf",
        }
        self.publish(
            {
                "both": {"title": "颱風", "resources": [resource, pdf]},
                "pdf": {"title": "颱風", "resources": [pdf]},
                "csv": {"title": "Typhoons", "resources": [pdf]},
            }
        )
        state = {
            "topic": "typhoons",
            "formats": formats(["CSV"], exclude=["PDF"]),
        }
        search = self.search(
            state, retrieval_text={"query": "typhoons", "query_zh": "颱風"}
        )
        (offer,) = search["filter_suggestions"]
        self.assertEqual(
            ("formats_exclude", 1), (offer["group"], offer["count"])
        )
        self.assertTrue(offer["example"]["url"].endswith("/both"))
        self.assertEqual(5, len(self.requests))
        clauses = self.requests[-1]["query"]["bool"]["should"][0]["bool"][
            "should"
        ]
        self.assertEqual(
            ["typhoons", "颱風"],
            [clause["multi_match"]["query"] for clause in clauses],
        )

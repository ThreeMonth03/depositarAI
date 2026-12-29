"""Check which words and translations count toward a suggestion."""

from tests.api.retrieval.fixtures.choices import SuggestionCase
from tests.support.dataset_fixtures import formats
from tests.support.sealed_catalog_fixture import _record


class FilterSuggestionTests(SuggestionCase):
    def test_empty_search_uses_each_part_and_both_numbers(self):
        self.publish(
            {
                name: {"title": title, "notes": notes, "resources": []}
                for name, title, notes in (
                    ("bees", "都市花園", "養蜂"),
                    ("hives", "養蜂", ""),
                    ("gauges", "River monitoring", "water quality"),
                    ("quakes", "Earthquake", ""),
                    ("shocks", "Earthquakes", ""),
                    ("data", "Earthquake data", ""),
                )
            }
        )
        for topic, expected in (
            ("養蜂 都市", 1),
            ("養蜂資料", 2),
            ('"water quality" rivers', 1),
            ("earthquakes", 3),
            ("earthquake", 3),
        ):
            with self.subTest(topic=topic):
                state = {"topic": topic, "file_access": formats(["available"])}
                (offer,) = self.search(state)["filter_suggestions"]
                self.assertEqual(expected, offer["count"])

    def test_one_removal_counts_only_the_topic(self):
        topic = {"title": "水質觀測"}
        entry = _record(1, "one")["resources"][0]
        linked = [{**entry, "url": "https://example.org/a.csv"}]
        self.publish(
            {
                "title": {**topic, "resources": []},
                "tag": {"tags": [{"name": "水質"}], "resources": []},
                "keyword": {"keywords": ["水質"], "resources": []},
                "notes": {"notes": "水質", "resources": []},
                "other": {
                    **topic,
                    "organization": {"title": "別處"},
                    "resources": linked,
                },
                "both": {
                    **topic,
                    "organization": {"title": "別處"},
                    "resources": [],
                },
                "already": {**topic, "resources": linked},
            }
        )
        state = {
            "topic": "水質",
            "file_access": formats(["available"]),
            "publisher": formats(["研究室"]),
        }
        search = self.search(state)
        access, publisher = search["filter_suggestions"]
        self.assertEqual(
            ("file_access_include", 2), (access["group"], access["count"])
        )
        self.assertEqual(
            ("publisher_include", 1), (publisher["group"], publisher["count"])
        )
        self.assertTrue(access["example"]["url"].endswith("/title"))
        self.assertTrue(publisher["example"]["url"].endswith("/other"))
        self.assertEqual(3, len(self.requests))
        self.assertEqual(
            1, sum(op == "rerank" for op, *_ in self.backend.calls)
        )

    def test_description_only_and_no_tag_only(self):
        self.publish(
            {
                "notes": {"notes": "Water quality", "resources": []},
                "tag": {"tags": [{"name": "water"}], "resources": []},
                "other": {"title": "Waterloo", "resources": []},
            }
        )
        state = {"topic": "water", "file_access": formats(["available"])}
        (choice,) = self.search(state)["filter_suggestions"]
        self.assertEqual(
            ("file_access_include", 1), (choice["group"], choice["count"])
        )
        state["topic"] = "water quality"
        (choice,) = self.search(state)["filter_suggestions"]
        self.assertEqual(1, choice["count"])

    def test_only_main_translation_and_subject_count_once(self):
        self.publish(
            {
                "both": {"title": "水質", "notes": "Water quality"},
                "english": {"notes": "Water quality"},
                "extra": {"title": "streams"},
                "expanded": {"title": "rivers"},
            }
        )
        state = {"topic": "水質", "formats": formats(["PDF"])}
        search = self.search(
            state,
            retrieval_text={
                "query": "水質",
                "query_en": ["water quality", "streams"],
                "search_words": "rivers",
            },
        )
        (offer,) = search["filter_suggestions"]
        self.assertEqual(2, offer["count"])
        self.assertEqual("formats_include", offer["group"])

    def test_topic_only_when_both_filters_block(self):
        self.publish(
            {
                "one": {"title": "Water", "resources": []},
                "two": {"title": "Rain", "resources": []},
            }
        )
        state = {
            "topic": "water",
            "formats": formats(["CSV"]),
            "publisher": formats(["別處"]),
        }
        (offer,) = self.search(state)["filter_suggestions"]
        self.assertEqual(("all", 1), (offer["group"], offer["count"]))
        self.assertEqual("Water", offer["example"]["title"])
        self.assertEqual(3, len(self.requests))
        state["topic"] = "snow"
        self.assertEqual([], self.search(state)["filter_suggestions"])

    def test_three_double_misses_cannot_hide_the_fourth_dataset(self):
        self.publish(
            {
                **{
                    name: {"title": "Water", "resources": []} for name in "abc"
                },
                "fourth": {"title": "Water station"},
            }
        )
        state = {
            "topic": "water",
            "formats": formats(["CSV"]),
            "publisher": formats(["別處"]),
        }
        (offer,) = self.search(state)["filter_suggestions"]
        self.assertEqual("publisher_include", offer["group"])
        self.assertEqual(1, offer["count"])
        self.assertEqual("Water station", offer["example"]["title"])
        self.assertEqual(3, len(self.requests))
        self.assertEqual(
            [_record(4, "fourth")["id"]],
            self.requests[-1]["query"]["bool"]["filter"][-1]["ids"]["values"],
        )

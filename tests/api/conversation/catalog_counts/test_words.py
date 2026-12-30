"""Check which words and phrases match titles and descriptions."""

import json
from pathlib import Path
from typing import Any

import pytest

from depositarai.api.conversation.execute.browse import _total
from depositarai.api.conversation.wire.types import SearchState
from tests.api.conversation.fixtures.catalog_counts import CatalogCase, answer

SENTENCES = Path(__file__).parents[4] / "web/tests/count-sentences.json"


@pytest.mark.parametrize("example", json.loads(SENTENCES.read_text("utf-8")))
def test_the_page_gets_the_sentence_that_it_takes_apart(
    example: dict[str, Any],
):
    parts = (example[key] for key in ("count", "unknown", "basis", "lang"))
    assert _total(*parts) == example["text"]


class CatalogQuestions(CatalogCase):
    def test_another_spelling_of_the_same_subject_is_still_counted(self):
        for saved, query, topic in (
            ("臺灣", "台灣有幾筆資料集？", "台灣"),
            ("“air quality”", "How many about air quality?", "air quality"),
            ("Air Quality", "How many about “air quality”?", "air quality"),
        ):
            with self.subTest(saved=saved):
                state = SearchState(topic=saved)
                self.assertEqual(
                    "ok", self.ask(query, topic=topic, state=state).status
                )

    def test_words_can_cross_fields_but_a_quoted_phrase_cannot(self):
        for doc, (title, notes) in zip(
            self.bundle.documents,
            (
                ("Air", "Quality"),
                ("Report", "AIR   QUALITY"),
                ("Quality of air", ""),
                ("空氣品質監測", ""),
                ("Air", ""),
            ),
            strict=True,
        ):
            doc.update(title=title, notes=notes)
        self.backend.translation = {"topic_zh": "空氣品質"}
        words = self.ask(
            "How many datasets are about air quality?", topic="air quality"
        )
        self.assertEqual(
            "4 datasets match: title and description together contain both "
            "“air” and “quality” or, in Chinese, “空氣品質”.",
            answer(words),
        )
        for topic in ("air quality", '"air quality"', "Air Quality"):
            with self.subTest(topic=topic):
                title = topic.strip('"')
                phrase = self.ask(
                    f'How many datasets mention "{title}"?',
                    topic=topic,
                )
                self.assertEqual(
                    "2 datasets match: title or description contains the "
                    f"exact phrase “{title}” or, in Chinese, “空氣品質”.",
                    answer(phrase),
                )
                self.assertEqual(self.backend.calls[-1][1], {"topic": title})
        self.backend.translation = {"topic_zh": None}
        single = self.ask("How many air datasets?", topic="air")
        self.assertEqual(
            "4 datasets match: title or description contains “air”.",
            answer(single),
        )

    def test_quoted_words_keep_their_endings_and_dataset_nouns(self):
        for doc, title in zip(
            self.bundle.documents,
            ("Earthquake data", "Earthquakes", "Earthquake", "data", ""),
            strict=True,
        ):
            doc.update(title=title, notes="")
        for text in ("Earthquake data", "Earthquakes"):
            with self.subTest(text=text):
                reply = self.ask(
                    f'How many datasets contain "{text}"?', topic=text
                )
                self.assertIn("1 dataset matches:", answer(reply))
                self.assertIn(f"“{text}”", answer(reply))

    def test_a_quotation_keeps_its_words_inside_a_longer_subject(self):
        for query, topic, titles, basis in (
            (
                'How many datasets about rivers "open data"?',
                "rivers open data",
                ("Open data on rivers", "Open the rivers", "Rivers"),
                "both “rivers” and the exact phrase “open data”",
            ),
            (
                'How many "about time" surveys?',
                "about time surveys",
                ("Surveys: about time", "Time surveys", "About surveys"),
                "both the exact phrase “about time” and “surveys”",
            ),
            (
                'How many "people\'s park" trails?',
                "people's park trails",
                ("People’s park trail", "Park trail of the people", "Trail"),
                "both the exact phrase “people's park” and “trails”",
            ),
            (
                'How many datasets on "air" and "quality"?',
                "air and quality",
                ("Air quality", "Air", "Quality and more"),
                "both “air” and “quality”",
            ),
        ):
            with self.subTest(query=query):
                self._titles(titles)
                self.assertEqual(
                    "1 dataset matches: title and description together "
                    f"contain {basis}.",
                    answer(self.ask(query, topic=topic)),
                )

    def test_a_han_quotation_keeps_its_words_and_drops_the_joining_one(self):
        for query, topic, titles, words in (
            (
                "交通「開放資料」有幾筆？",
                "交通開放資料",
                ("交通的開放資料", "交通開放空間", "開放資料"),
                "「交通」和「開放資料」",
            ),
            (
                "河川「監測資料」有幾筆？",
                "河川「監測資料」",
                ("河川的監測資料", "河川監測站", "資料"),
                "「河川」和「監測資料」",
            ),
            (
                "「空氣」和「品質」有幾筆資料集？",
                "空氣和品質",
                ("空氣品質", "空氣", "品質和其他"),
                "「空氣」和「品質」",
            ),
        ):
            with self.subTest(query=query):
                self._titles(titles)
                self.assertEqual(
                    f"有 1 筆資料集符合：標題和描述合起來包含{words}。",
                    answer(self.ask(query, topic=topic)),
                )

    def test_han_is_one_part_and_quoted_translation_is_a_phrase(self):
        for doc, (title, notes) in zip(
            self.bundle.documents,
            (
                ("空氣", "品質"),
                ("空氣的品質", ""),
                ("每日空氣品質監測", ""),
                ("Air", "quality"),
                ("Air quality", "空氣品質"),
            ),
            strict=True,
        ):
            doc.update(title=title, notes=notes)
        plain = self.ask("空氣品質有幾筆資料集？", topic="空氣品質")
        self.assertEqual(
            "有 2 筆資料集符合：標題或描述包含「空氣品質」。", answer(plain)
        )
        self.backend.english = {"topic_en": ["air quality"]}
        translated = self.ask("空氣品質有幾筆資料集？", topic="空氣品質")
        self.assertEqual(
            "有 3 筆資料集符合：標題和描述合起來包含「空氣品質」，"
            "或英文「air」和「quality」。",
            answer(translated),
        )
        quoted = self.ask("「空氣品質」有幾筆資料集？", topic="空氣品質")
        self.assertEqual(
            "有 2 筆資料集符合：標題或描述包含「空氣品質」，"
            "或英文完整詞組「air quality」。",
            answer(quoted),
        )

    def test_count_in_force_uses_the_saved_subject_and_names_the_parts(self):
        for doc in self.bundle.documents:
            doc.update(title="air", notes="quality")
        for topic, expected in (
            (
                "air quality",
                "5 datasets match: title and description together contain "
                "both “air” and “quality”.",
            ),
            (
                "“air quality”",
                "No dataset matches: title or description contains the "
                "exact phrase “air quality”.",
            ),
        ):
            state = SearchState(topic=topic)
            reply = self.ask("How many of these?", state=state)
            self.assertEqual(expected, answer(reply))
            self.assertEqual(state, reply.state)

    def test_only_the_quoted_part_requires_adjacency(self):
        for doc, title in zip(
            self.bundle.documents,
            ("water quality", "water", "quality water", "water", "water"),
            strict=True,
        ):
            doc.update(title=title, notes="rivers quality")
        reply = self.ask(
            'How many "water quality" rivers datasets?',
            topic="water quality rivers",
        )
        self.assertEqual(
            "1 dataset matches: title and description together contain "
            "both the exact phrase “water quality” and “rivers”.",
            answer(reply),
        )

    def test_count_keeps_the_visitors_spelling(self):
        self.bundle.documents[0].update(title="臺灣", notes="")
        reply = self.ask("台灣有幾筆資料集？", topic="台灣")
        self.assertIn("有 1 筆資料集符合", answer(reply))
        self.assertIn("「台灣」", answer(reply))

    def test_count_matches_whole_latin_words_and_both_scripts(self):
        for doc in self.bundle.documents:
            doc.update(
                title="Housing prices", notes="Business register, cafés"
            )
        self.bundle.documents[0]["title"] = "Rice, bus, café, 臺灣鐵路、水質"
        for topic in (
            "rice",
            "bus",
            "café",
            "台灣鐵路",
            "水質資料集",
            "rice data",
            "bus dataset",
            "rice datasets",
        ):
            with self.subTest(topic=topic):
                reply = self.ask(
                    f"How many {topic}?", topic=topic, locale="en"
                )
                self.assertIn("1 dataset matches: ", answer(reply))

    def test_count_uses_the_subject_without_the_dataset_noun(self):
        for doc in self.bundle.documents:
            doc.update(title="河川水質", notes="")
        reply = self.ask("有幾筆河川水質資料？", "count", "河川水質資料")
        self.assertIn("包含「河川水質」", answer(reply))
        self.assertIn("有 5 筆資料集符合", answer(reply))

    def test_count_phrase_variants_keep_the_subject_and_word_edges(self):
        for doc, title in zip(
            self.bundle.documents,
            ("地震", "earthquake", "earthquakes", "earthquakes2", "quakes"),
            strict=True,
        ):
            doc.update(title=title, notes="")
        for topic in ("地震的", "地震相關", "有關地震的"):
            with self.subTest(topic=topic):
                reply = self.ask(f"{topic}資料總共幾筆？", topic=topic)
                self.assertIn("1 筆", answer(reply))
                self.assertIn("「地震」", answer(reply))
        for topic in ("earthquakes", "about earthquakes", "Earthquakes"):
            with self.subTest(topic=topic):
                reply = self.ask(f"How many datasets on {topic}?", topic=topic)
                self.assertIn("2 datasets", answer(reply))
                self.assertIn("“earthquakes”", answer(reply).lower())
                self.assertNotIn("“earthquake”", answer(reply).lower())

    def test_each_part_of_one_form_can_appear_in_either_field(self):
        for doc, title, notes in zip(
            self.bundle.documents,
            (
                "都市花園",
                "養蜂",
                "River monitoring",
                "quality",
                "water quality",
            ),
            ("養蜂", "", "water quality", "rivers", "riverbed"),
            strict=True,
        ):
            doc.update(title=title, notes=notes)
        for topic, count in (
            ("「養蜂」 都市", 1),
            ('"water quality" rivers', 1),
            ("養蜂資料", 2),
        ):
            with self.subTest(topic=topic):
                reply = self.ask(
                    f"How many {topic} datasets?", topic=topic, locale="en"
                )
                self.assertTrue(
                    answer(reply).startswith(str(count)), answer(reply)
                )
        reply = self.ask(
            "How many of these?", state=SearchState(topic="養蜂 都市")
        )
        self.assertIn("1 dataset matches:", answer(reply))

    def test_count_displays_the_words_as_written(self):
        for word in ("beaches", "Texas", "mosquitoes"):
            reply = self.ask(f"How many {word} datasets?", topic=word)
            self.assertIn(f"“{word}”", answer(reply))
            self.assertNotIn(f"“{word[:-1]}”", answer(reply))

    def test_count_keeps_names_and_inside_words(self):
        for doc in self.bundle.documents:
            doc.update(title="地震", notes="housing price")
        for topic in (
            "地震風險",
            "地震的歷史",
            "housing prices index",
            "aboutness",
            "business",
        ):
            with self.subTest(topic=topic):
                reply = self.ask(
                    f"How many {topic} datasets?", topic=topic, locale="en"
                )
                self.assertIn("No dataset matches", answer(reply))

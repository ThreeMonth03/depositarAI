"""Check counts with format, period and publisher conditions."""

from dataclasses import replace

from depositarai.api.conversation.wire.types import SearchState, TurnRequest
from tests.api.conversation.fixtures.catalog_counts import (
    CatalogCase,
    answer,
    count_once,
)


class CatalogQuestions(CatalogCase):
    def test_a_count_and_a_list_by_year_offer_the_filters_of_their_cards(self):
        for row in self.rows:
            row["publisher"] = ["Bay Lab"]
        for query, plan in (
            ("How many datasets?", {"kind": "count", "roles": {}}),
            ("2020", {"kind": "new_search", "roles": {"1": "include"}}),
        ):
            with self.subTest(query=query):
                self.backend.plan = {**plan, "topic": None}
                search = self.run_turn(query=query, top_k=2).search
                self.assertEqual("catalog-selection", search.ranking)
                facets = search.model_dump()["facets"]
                option = {"value": "Bay Lab", "count": 2}
                self.assertEqual([option], facets["publisher"])
                # No dataset of this catalog has a licence.
                self.assertNotIn("licence", facets)

    def test_a_count_takes_the_narrower_of_two_licences_like_a_search(self):
        self.rows[0]["licence"] = ["open", "cc-by"]
        for row in self.rows[1:]:
            row["licence"] = ["open", "pd"]
        first = self.bundle.documents[0]["dataset_id"]
        for query, count in (
            ("有幾筆可以商用的 CC BY 資料集？", "有 1 筆"),
            (
                "How many CC BY datasets can be used commercially?",
                "1 dataset matches",
            ),
        ):
            with self.subTest(query=query):
                reply = self.ask(query, roles={"1": "include", "2": "include"})
                self.assertEqual(["cc-by"], reply.state.licence.include)
                self.assertIn(count, answer(reply))
                self.assertEqual(
                    [first], [card.dataset_id for card in reply.search.cards]
                )

    def test_a_count_takes_each_of_two_licences_with_or(self):
        self.rows[0]["licence"] = ["open", "cc-by"]
        for row in self.rows[1:]:
            row["licence"] = ["open", "pd"]
        for query in (
            "How many datasets are CC BY or for commercial use?",
            "How many datasets are CC BY OR for commercial use?",
            "有幾筆可以商用或 CC BY 的資料集？",
        ):
            with self.subTest(query=query):
                reply = self.ask(query, roles={"1": "include", "2": "include"})
                self.assertCountEqual(
                    ["cc-by", "open"], reply.state.licence.include
                )
                self.assertIn(str(len(self.rows)), answer(reply))

    def test_a_count_names_the_unapplied_exclusion(self):
        for query, topic, value in (
            ("How many bird datasets except gulls?", "bird", "gulls"),
            ("鳥類資料集有幾筆，不要海鷗？", "鳥類", "海鷗"),
        ):
            with self.subTest(query=query):
                result = self.ask(query, topic=topic)
                self.assertEqual("ok", result.status)
                (notice,) = result.notices
                self.assertEqual("conditions_omitted", notice.items[0]["code"])
                self.assertIn("conditions_omitted", result.warning_codes)
                self.assertIn(value, notice)

    def test_page_language_wins_over_the_question(self):
        self.assertIn(
            "The catalog has 5 datasets.",
            answer(self.ask("有幾筆資料集？", locale="en")),
        )
        self.assertIn(
            "目錄共有 5 筆資料集。",
            answer(self.ask("How many datasets?", locale="zh-TW")),
        )

    def test_two_languages_count_the_datasets_of_both(self):
        languages = (["zho"], ["zho"], ["eng"], ["zho", "eng"], ["jpn"])
        for row, codes in zip(self.rows, languages, strict=True):
            row["language"] = codes
        for query, expected in (
            ("How many Chinese or English datasets?", "4 datasets match"),
            ("有幾筆英文和中文的資料？", "有 4 筆資料集符合"),
            ("How many English datasets?", "2 datasets match"),
        ):
            with self.subTest(query=query):
                reply = self.ask(query, roles={"1": "include"})
                self.assertIn(expected, answer(reply))

    def test_a_count_names_a_language_and_a_data_type_as_a_card_does(self):
        self._titles(["water"] * 5)
        for row in self.rows:
            row.update(language=["jpn"], data_type=["doc"])
        state = SearchState(
            topic="water",
            language={"include": ["jpn"]},
            data_type={"include": ["doc"], "exclude": ["Survey"]},
        )
        for query, shown in (
            (
                "其中有幾筆 CSV？",
                "資料類型 文件，資料類型不含 Survey，語言 日文",
            ),
            (
                "How many of these have CSV?",
                "Data type Document, Data type not Survey, Language Japanese",
            ),
        ):
            with self.subTest(query=query):
                reply = self.ask(query, roles={"1": "include"}, state=state)
                self.assertIn(shown, answer(reply))

    def test_dataset_classifiers_do_not_become_a_subject(self):
        for query in (
            "有幾個資料集是CSV？",
            "有多少個CSV資料集？",
            "請問有多少個CSV資料集？",
        ):
            with self.subTest(query=query):
                reply = self.ask(query, roles={"CSV": "include"})
                self.assertIn("有 1 筆資料集符合：格式 CSV。", answer(reply))

    def test_only_the_count_without_a_topic_includes_the_csv(self):
        from depositarai.website_backend.sessions import Session
        from depositarai.website_backend.turn import _project_result, _settle

        for doc in self.bundle.documents:
            doc.update(title="rainfall", notes="")
        self.backend.translation = {"topic_zh": "火山"}
        with_topic = self.ask(
            "How many volcano datasets have a CSV file?",
            topic="volcano",
            roles={"CSV": "include"},
        )
        self.assertIn("No dataset matches:", answer(with_topic))
        session = Session(expires=1)
        request = TurnRequest(
            query="How many volcano datasets have a CSV file?"
        )
        _settle(session, with_topic, request)
        self.assertNotIn("count_version", _project_result(session, with_topic))
        without_topic = self.ask(
            "How many datasets have a CSV file?", roles={"CSV": "include"}
        )
        self.assertIn("1 dataset matches: format CSV.", answer(without_topic))

    def test_only_unknowns_keep_the_basis_and_doubt_in_one_sentence(self):
        self._titles(["groundwater", "groundwater", "rainfall"])
        self.rows[0]["resource_declared_formats"] = [""]
        self.backend.translation = {"topic_zh": "地下水"}
        for kind in ("count", "top_publisher", "years"):
            with self.subTest(kind=kind):
                reply = self.ask(
                    "How many CSV datasets about groundwater are there?",
                    kind,
                    "groundwater",
                    roles={"CSV": "include"},
                )
                self.assertEqual(
                    "No confirmed match: title or description contains "
                    "“groundwater” or, in Chinese, “地下水”, format CSV. "
                    "1 dataset can’t be checked, because the catalog "
                    "doesn’t say enough about it.",
                    answer(reply),
                )

    def test_only_unknowns_in_both_languages(self):
        for row in self.rows[:3]:
            row["resource_declared_formats"] = [""]
        for locale, expected in (
            (
                "en",
                "No confirmed match: format CSV. 3 datasets can’t be "
                "checked, because the catalog doesn’t say enough about "
                "them.",
            ),
            (
                "zh-TW",
                "沒有確認符合的資料集：格式 CSV。另有 3 筆的資訊不足，"
                "無法確認是否符合。",
            ),
        ):
            with self.subTest(locale=locale):
                reply = self.ask(
                    "How many datasets have a CSV file?",
                    roles={"CSV": "include"},
                    locale=locale,
                )
                self.assertEqual(expected, answer(reply))
                self.assertIsNone(reply.count_selection)

    def test_counts_before_page_limit_and_separates_unknowns(self):
        self.rows[1]["resource_declared_formats"] = [""]
        reply = self.ask(
            "How many datasets have a CSV file?", roles={"CSV": "include"}
        )
        self.assertIn("CSV", answer(reply))
        self.assertIn("1 dataset matches: format CSV.", answer(reply))
        self.assertIn("1 more can’t be checked", answer(reply))
        self.assertEqual(["CSV"], reply.state.formats.include)

    def test_water_quality_with_format_and_open_period(self):
        for doc in self.bundle.documents:
            doc.update(title="water quality 水質", notes="")
        self.rows[2]["temporal"] = {"start": "2018", "end": "2019"}
        for query, topic in (
            (
                "How many CSV datasets about water quality since 2020?",
                "water quality",
            ),
            ("2020 年以後有幾筆水質的資料集提供 CSV？", "水質的"),
        ):
            with self.subTest(query=query):
                reply = self.ask(
                    query,
                    topic=topic,
                    roles={
                        "CSV": "include",
                        "2020" if topic.isascii() else "2020 年": "from",
                    },
                )
                self.assertIn("CSV", answer(reply))
                self.assertIn(
                    "period from 2020"
                    if topic.isascii()
                    else "時間從 2020 起",
                    answer(reply),
                )
                self.assertIn(
                    "No dataset" if topic.isascii() else "沒有資料集",
                    answer(reply),
                )

    def test_count_keeps_another_title_year_separate(self):
        for row in self.rows:
            row["temporal"] = {"start": "2019", "end": "2020"}
        self.rows[0]["temporal"] = {"start": None, "end": None}
        self.rows[0]["title_coverage"] = {"start": "2019", "end": "2020"}
        self.rows[1]["temporal"] = {"start": "2023", "end": "2023"}
        self.rows[2]["temporal"] = {"start": None, "end": None}
        self.rows[2]["title_coverage"] = {"start": "2015", "end": "2015"}
        reply = self.ask("2023 年有幾筆資料集？", roles={"1": "include"})
        self.assertIn("有 1 筆資料集符合", answer(reply))
        self.assertIn("另有 1 筆的資訊不足", answer(reply))

    def test_period_and_format_on_a_topic(self):
        for doc in self.bundle.documents:
            doc.update(title="雨量 rainfall", notes="")
        self.rows[2]["temporal"] = {"start": "2015", "end": "2018"}
        for query, topic, period in (
            (
                "How many rainfall datasets since 2019?",
                "rainfall",
                "period from 2019",
            ),
            ("2019 年後有幾筆雨量資料集？", "雨量", "時間從 2019 起"),
        ):
            with self.subTest(query=query):
                reply = self.ask(query, topic=topic, roles={"1": "from"})
                self.assertIn(period, answer(reply))
                self.assertIn(
                    ("4 datasets" if topic.isascii() else "4 筆"),
                    answer(reply),
                )
        for query, topic in (
            ("How many rainfall datasets are CSV?", "rainfall"),
            ("雨量資料集有幾筆是 CSV？", "雨量"),
        ):
            with self.subTest(query=query):
                reply = self.ask(query, topic=topic, roles={"CSV": "include"})
                self.assertIn("CSV", answer(reply))
                self.assertIn(
                    "1 dataset" if topic.isascii() else "1 筆", answer(reply)
                )

    def test_count_with_copied_particle_and_format(self):
        for doc in self.bundle.documents:
            doc.update(title="地震", notes="")
        reply = self.ask(
            "有幾筆地震的資料集有 CSV？",
            topic="地震的",
            roles={"CSV": "include"},
        )
        self.assertIn("1 筆", answer(reply))
        self.assertIn("「地震」，格式 CSV", answer(reply))

    def test_signed_format_is_an_additional_test(self):
        state = SearchState(topic="rain", formats={"include": ["PDF"]})
        for doc in self.bundle.documents:
            doc.update(title="Rain", notes="")
        self.rows[0]["resource_declared_formats"].append("CSV")
        plain = self.ask(
            "How many of these have CSV?", state=state, roles={"CSV": "also"}
        )
        for role in ("only", "also"):
            with self.subTest(role=role):
                reply = self.ask(
                    "How many of these have format:CSV?",
                    state=state,
                    roles={"1": role},
                )
                self.assertIn("1 dataset matches:", answer(reply))
                self.assertIn("format PDF, format CSV", answer(reply))
                self.assertEqual(answer(plain), answer(reply))

    def test_count_refuses_alternative_bounds_and_negated_bound(self):
        for query, roles in (
            ("How many before:2014 OR after:2010?", ["until", "from"]),
            ("How many after:2010 OR before:2014?", ["from", "until"]),
            ("有幾筆 before:2014 或 after:2010？", ["until", "from"]),
            ("有幾筆不是 before:2014？", ["exclude"]),
        ):
            with self.subTest(query=query):
                numbered = {str(n): role for n, role in enumerate(roles, 1)}
                self.backend.plan = count_once(roles=numbered)
                self.backend.calls.clear()
                reply = self.run_turn(query=query)
                self.assertEqual("clarification_required", reply.status)
                self.assertEqual("catalog_count", reply.reason)
                self.assertTrue(answer(reply))
                calls = [op for op, *_ in self.backend.calls]
                self.assertEqual(2, calls.count("conversation_plan"))

    def test_count_requires_both_formats_with_or_without_labels(self):
        for query in (
            "How many have both PDF and CSV?",
            "How many have both format:PDF and format:CSV?",
            "有幾筆同時有格式:PDF 和格式:CSV？",
        ):
            with self.subTest(query=query):
                reply = self.ask(
                    query, roles={"1": "include", "2": "include"}, locale="en"
                )
                self.assertEqual("ok", reply.status)
                self.assertIn("No dataset matches", answer(reply))
                self.assertIn("PDF and CSV", answer(reply))

    def test_count_handles_formats_but_refuses_two_places(self):
        reply = self.ask(
            "How many datasets have CSV or PDF?",
            roles={"CSV": "include", "PDF": "include"},
        )
        self.assertIn("5 datasets match: format CSV / PDF.", answer(reply))
        reply = self.ask("有幾筆不是 PDF 的資料集？", roles={"PDF": "exclude"})
        self.assertIn("1 筆", answer(reply))
        self.assertIn("格式不含 PDF", answer(reply))
        for query in (
            "台南和台北有幾筆資料集？",
            "How many datasets in Tainan and Taipei?",
        ):
            with self.subTest(query=query):
                reply = self.ask(query, roles={"1": "include", "2": "include"})
                self.assertEqual("clarification_required", reply.status)

    def test_publisher_beside_a_format_is_never_dropped(self):
        self.rows[2]["publisher"] = ["Bay Lab"]
        self.bundle.documents[2]["organization_id"] = "bay"
        self.engine.search.facets.bundle = replace(self.bundle)
        for name, tail in (("Bay Lab", "CSV only"), ("East Lab", "and CSV")):
            with self.subTest(name=name):
                query = f"How many datasets published by {name} {tail}?"
                self.backend.plan = count_once()
                reply = self.run_turn(query=query)
                if name == "Bay Lab":
                    self.assertIn("Bay Lab", answer(reply))
                    self.assertIn("1 dataset matches: ", answer(reply))
                else:
                    self.assertEqual("clarification_required", reply.status)
                    self.assertNotIn("dataset matches", answer(reply))
                    self.assertIn(name, answer(reply))

"""Check publisher totals and the years covered by matching datasets."""

from tests.api.conversation.fixtures.catalog_counts import CatalogCase, answer


class CatalogQuestions(CatalogCase):
    def test_publisher_ties_use_only_literal_title_or_notes(self):
        for doc in self.bundle.documents:
            doc.update(title="river", notes="", content="water")
        self.bundle.documents[0]["title"] = "Water and soil"
        self.bundle.documents[1]["notes"] = "water"
        self.bundle.documents[2]["notes"] = "water"
        self.rows[0]["publisher"] = ["B", "B"]
        self.rows[1]["publisher"] = ["A"]
        self.rows[3]["publisher"] = ["C"]
        reply = self.ask(
            "Which publisher has the most datasets about water?",
            "top_publisher",
            "water",
        )
        self.assertIn("title or description contains “water”", answer(reply))
        self.assertTrue(reply.search.more_relevant)
        self.assertEqual(1, len(reply.search.cards))
        self.assertIn("3 datasets match", reply.followup_notice)
        self.assertIn("A, B (1 each)", reply.followup_notice)
        self.assertIn("1 names no publisher.", answer(reply))

    def test_coverage_intervals_keep_gaps_and_ignore_file_years(self):
        for doc in self.bundle.documents:
            doc["title"] = "空氣品質"
        self.rows[0]["temporal"] = {"start": "2016", "end": "2018"}
        self.rows[1]["temporal"] = {"start": "2017", "end": "2019"}
        self.rows[2]["temporal"] = {"start": None, "end": None}
        self.rows[2]["title_coverage"] = {"start": "2022", "end": "2022"}
        self.rows[3]["temporal"] = {"start": "2021", "end": None}
        self.rows[3]["file_years"] = [2023]
        reply = self.ask("哪些年份有空氣品質資料？", "years", "空氣品質")
        self.assertTrue(reply.search.more_relevant)
        self.assertIn("2016–2020、2022", reply.followup_notice)
        self.assertIn("有 1 筆沒有標示完整的期間", answer(reply))
        self.assertNotIn("2023", answer(reply))

    def test_publisher_is_the_group_not_the_subject(self):
        self.rows[0]["publisher"] = ["A"]
        reply = self.ask("哪個發布者的資料集最多？", "top_publisher", "發布者")
        self.assertIn("目錄共有 5 筆資料集。", answer(reply))
        self.assertIn("發布最多的是 A（1 筆）。", answer(reply))
        english = self.ask(
            "Which publisher has the most datasets?", "top_publisher"
        )
        self.assertIn("A (1).", answer(english))

    def test_more_than_ten_leaders_are_explicitly_truncated(self):
        for index, row in enumerate(self.rows):
            row["publisher"] = [f"P{index}{n}" for n in range(3)]
        reply = self.ask("哪個發布者的資料集最多？", "top_publisher")
        self.assertIn("僅列前 10 個", answer(reply))
        self.assertEqual(10, answer(reply).count("P"))
        self.assertNotIn("P40", answer(reply))

"""Check how file names and preferences become format filters and notices."""

from tests.api.conversation.fixtures.search import SearchCase
from tests.support.dataset_fixtures import PLAN, formats, report


class ColleagueSearchTests(SearchCase):
    def test_document_and_spreadsheet_words_select_formats(self):
        previous = {"topic": "橋梁巡查照片", "formats": formats(["PDF"])}
        for query, topic, expected in (
            ("改查河堤材料清冊，Excel 的", "河堤材料清冊", ["XLSX"]),
            ("也要防災演練指引，Word 版有嗎", "防災演練指引", ["DOCX"]),
            ("找溪流濁度的 spreadsheet", "溪流濁度", ["CSV", "XLSX"]),
            ("林道維護要可編輯的文件", "林道維護", ["DOCX"]),
            ("想下載鹽度試算表", "鹽度", ["CSV", "XLSX"]),
        ):
            with self.subTest(query=query):
                self.backend.plan = {
                    **PLAN,
                    "topic": topic,
                    "roles": {"1": "also"},
                }
                reply = self.turn(query, state=previous)
                self.assertEqual("ok", reply["status"])
                self.assertEqual(topic, reply["state"]["topic"])
                self.assertEqual(formats(expected), reply["state"]["formats"])
                self.assertEqual([], reply["notices"])

    def test_word_preference_keeps_search_available(self):
        self.backend.plan = {
            **PLAN,
            "topic": "渠溝採樣指引",
            "roles": {"Word": "unsure"},
        }
        reply = self.turn("找渠溝採樣指引，最好是 Word 版")
        self.assertEqual("ok", reply["status"])
        self.assertIsNone(reply["state"]["formats"])
        self.assertEqual(1, len(reply["notices"]))
        self.assertIn("Word", reply["notices"][0])

    def test_geospatial_file_names_keep_their_own_format(self):
        for word, label in (
            ("GeoPackage", "GPKG"),
            ("GPKG", "GPKG"),
            ("GeoTIFF", "GEOTIFF"),
            ("geotif", "GEOTIFF"),
        ):
            with self.subTest(word=word):
                self.backend.plan = {
                    **PLAN,
                    "topic": "河谷航測",
                    "roles": {word: "include", "CSV": "include"},
                }
                reply = self.turn(f"找河谷航測，需要 {word}，副檔名 CSV")
                self.assertEqual("ok", reply["status"])
                self.assertEqual(formats([label]), reply["state"]["formats"])
                self.assertEqual(
                    ["csv"], reply["state"]["extensions"]["include"]
                )
                self.assertEqual([], reply["notices"])

    def test_verified_formats_are_applied_in_multiple_languages(self):
        for query, subject, fmt in (
            ("請篩出 HEIC 格式的水質照片", "水質照片", "HEIC"),
            ("Find water quality photos, HEIC only.", "water quality", "HEIC"),
            ("水質採樣的照片請限 HEIC files", "水質採樣", "HEIC"),
            ("菊芳國家公園的環境錄音，限 WAV", "環境錄音", "WAV"),
            (
                "WAV files from Cuc Phuong National Park",
                "Cuc Phuong National Park",
                "WAV",
            ),
            ("Cuc Phuong 的 soundscape，改 WAV", "soundscape", "WAV"),
        ):
            with self.subTest(query=query):
                self.backend.plan = {
                    **PLAN,
                    "topic": subject,
                    "roles": {fmt: "include"},
                }
                reply = self.turn(query)
                self.assertEqual("ok", reply["status"])
                self.assertEqual(
                    formats([fmt]),
                    reply["search"]["applied_conditions"]["formats"],
                )
                self.assertIsNone(reply["state"]["extensions"])
                self.assertEqual([], reply["notices"])

    def test_a_long_question_keeps_the_match_of_a_title(self):
        park = "Cuc Phuong National Park"
        self.backend.plan = {
            **PLAN,
            "topic": park,
            "roles": {"WAV": "include"},
        }
        self.backend.retrieval = report(
            None, count=2, conditions={"formats": formats(["WAV"])}
        )
        rows = self.backend.retrieval["results"]
        # Only the second one has a verified WAV file here.
        rows[0]["title"] = "Soundscape of Ba Be National Park"
        rows[1]["title"] = f"Soundscape of {park}"
        self.score([-18.0, -15.0])
        reply = self.turn(
            f"Do you know where the WAV recordings from {park} are that a "
            "ranger made at night?",
            top_k=2,
        )
        self.assertIn("ranger", reply["retrieval_text"]["query"])
        self.assertEqual(1, reply["search"]["relevant_count"])

    def test_unsupported_file_word_gets_one_notice(self):
        for query, topic, label in (
            (
                "Find harbour spectra, preferably MATLAB files.",
                "harbour spectra",
                "MATLAB",
            ),
            ("找鹽沼樣方，最好有 R analysis script", "鹽沼樣方", "R analysis"),
        ):
            with self.subTest(query=query):
                self.backend.plan = {**PLAN, "topic": topic}
                reply = self.turn(query)
                self.assertEqual("ok", reply["status"])
                self.assertEqual(1, len(reply["notices"]))
                self.assertIn(label, reply["notices"][0])

    def test_file_notice_preserves_other_soft_preferences(self):
        self.backend.plan = {**PLAN, "topic": "lake temperatures"}
        reply = self.turn(
            "Find lake temperatures, ideally MATLAB files with notes."
        )
        self.assertEqual("ok", reply["status"])
        self.assertEqual(1, sum("MATLAB" in n for n in reply["notices"]))

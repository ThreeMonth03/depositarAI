"""Check how a search finds or excludes a version of a dataset."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from depositarai.api.conversation import cues
from depositarai.catalog.coverage import dated_versions
from depositarai.catalog.query import MAX_QUERY_CHARS
from tests.api.conversation.fixtures.search import SearchCase
from tests.support.dataset_fixtures import IDS, PLAN, formats, report
from tests.support.growth import cost_ratio


class ResourceVersionCueTests(unittest.TestCase):
    def test_month_and_latest_version_wording(self):
        for query, expected in (
            ("上個月的版本呢？", "上個月"),
            ("有沒有上個月的版本還有同一頁？", "上個月"),
            ("請問2026年 3月的版本也還在同一頁嗎？", "2026年 3月"),
            ("What about the version from March 2026?", "2026-03"),
            (
                "Do you have last month's dataset snapshot please?",
                "last month",
            ),
            ("2026-03 snapshot? archived", "2026-03"),
            ("上個月的版本資料", None),
            ("「上個月的版本」", None),
            ("最新版本", "latest"),
        ):
            with self.subTest(query=query):
                self.assertEqual(expected, cues.resource_version(query))

    def test_month_version_does_not_retry_overlapping_page_cues(self):
        # The phrase also reads as two shorter cues. A grammar that retries
        # both readings doubles its work with every repetition.
        def query(repetitions: int):
            return "上個月的版本" + "還有同一頁" * repetitions + "資料"

        self.assertIsNone(cues.resource_version(query(12)))
        ratio = cost_ratio(
            lambda text, ending: cues.resource_version(text + ending),
            query(4),
            query(12),
        )
        self.assertLess(ratio, 10)

    def test_month_version_at_query_limit(self):
        prefix = "上個月的版本"
        for ending, expected in (("？", "上個月"), ("資料", None)):
            query = (
                prefix
                + "呢" * (MAX_QUERY_CHARS - len(prefix) - len(ending))
                + ending
            )
            self.assertEqual(expected, cues.resource_version(query))


class ColleagueSearchTests(SearchCase):
    def test_short_year_follows_verified_series_era(self):
        topic = "潮位監測季報"
        self.backend.plan = {**PLAN, "topic": topic}
        self.score([4, 3, 2, -13, -14])
        first = self.turn(topic, top_k=5)
        ids = [card["dataset_id"] for card in first["search"]["cards"][:3]]
        metadata = {}
        for dataset_id, month in zip(ids, (2, 5, 8), strict=True):
            period = f"2024-{month:02d}"
            metadata[dataset_id] = {
                "title": f"{topic}113年{month}月",
                "title_coverage": {"start": period, "end": period},
                "publisher": ("測試測站",),
            }
        self.backend.plan["roles"] = {"1": "include"}
        for query, period in (
            ("那113年8月的呢？", "2024-08"),
            ("那113年的呢？", "2024"),
        ):
            with (
                self.subTest(query=query),
                patch(
                    "depositarai.api.conversation.actions.sealed_bundle",
                    return_value=SimpleNamespace(condition_metadata=metadata),
                ),
            ):
                reply = self.turn(
                    query,
                    state=first["state"],
                    previous_dataset_ids=ids,
                    previous_search=first["retrieval_text"],
                    top_k=5,
                )
                self.assertEqual("ok", reply["status"])
                self.assertEqual(period, reply["state"]["time"]["start"])
                self.assertEqual(topic, reply["state"]["topic"])
        metadata[ids[-1]] = {
            **metadata[ids[-1]],
            "title": "河口水質 - 113年8月",
        }
        with patch(
            "depositarai.api.conversation.actions.sealed_bundle"
        ) as bundle:
            bundle.return_value.condition_metadata = metadata
            reply = self.turn(
                "那113年8月的呢？",
                state=first["state"],
                previous_dataset_ids=ids,
                previous_search=first["retrieval_text"],
                top_k=5,
            )
        self.assertEqual("ok", reply["status"])
        self.assertEqual("2024-08", reply["state"]["time"]["start"])
        reply = self.turn("那113年8月的呢？", state=first["state"])
        self.assertEqual("ok", reply["status"])
        self.assertEqual("2024-08", reply["state"]["time"]["start"])

    def test_initial_search_can_link_a_unique_dated_version(self):
        topic = "沿岸植物清冊"
        self.backend.plan = {
            **PLAN,
            "topic": topic,
            "roles": {"最新": "include", "CSV": "include"},
        }
        self.score([4, -13, -14])
        self.backend.retrieval = report(
            topic, count=3, conditions={"formats": formats(["CSV"])}
        )
        dataset = self.backend.retrieval["results"][0]
        resources = [
            {"id": IDS[0], "format": "CSV", "name": "shore_v20260108"},
            {"id": IDS[1], "format": "CSV", "name": "shore_v20251203"},
            {"id": IDS[2], "format": "PDF", "name": "shore_v20260112.pdf"},
            {"id": IDS[3], "format": "CSV", "name": "shore_v20260230"},
        ]
        versions = dated_versions(dataset["url"], resources)
        with (
            patch(
                "depositarai.api.conversation.catalog_records.sealed_bundle"
            ) as bundle,
            patch(
                "depositarai.api.conversation.execute.version_file.catalog_display_metadata",
                return_value={
                    IDS[0]: {
                        "resources": [
                            {
                                **resources[0],
                                "url": "https://example.test/shore.csv",
                            }
                        ]
                    }
                },
            ) as display,
        ):
            bundle.return_value.condition_metadata = {
                IDS[0]: {"dated_versions": versions}
            }
            first = self.turn("沿岸植物清冊的最新版想拿 CSV 檔")
            self.assertEqual("2026-01-08", first["version_resource"]["date"])
            self.assertEqual(
                f"{dataset['url']}/resource/{IDS[0]}",
                first["version_resource"]["url"],
            )
            self.assertFalse(first["search"]["cards"][0]["resource_context"])
            display.return_value[IDS[0]]["resources"] = resources
            missing = self.turn("沿岸植物清冊的最新版想拿 CSV 檔")
            self.assertNotIn("version_resource", missing)
            self.assertEqual(
                {
                    "code": "version_unlinked",
                    "params": {
                        "value": "shore_v20260108",
                        "date": "2026-01-08",
                    },
                    "text": "檔案版本 2026-01-08 · shore_v20260108。"
                    "此目錄未提供檔案連結。",
                },
                missing["notice_details"]["followup_notice"],
            )
            bundle.return_value.condition_metadata[IDS[0]] = {}
            unknown = self.turn("沿岸植物清冊的最新版想拿 CSV 檔")
            notice = unknown["notice_details"]["followup_notice"]
            self.assertEqual("version_unconfirmed", notice["code"])
            self.assertNotIn("version_resource", unknown)
            self.score([4, 3, -14])
            ambiguous = self.turn("沿岸植物清冊的最新版想拿 CSV 檔")
            self.assertNotIn("version_resource", ambiguous)

    def test_version_exclusion_preserves_exact_match_and_other_families(self):
        topic = "Nova 5.0 localization"
        self.backend.plan = {**PLAN, "topic": topic}
        self.backend.retrieval = report(topic, count=5)
        titles = (
            "Nova 5.0 translations",
            "Nova 4.2 translations",
            "Aster 4.2 translations",
            "Nova 4.20.1 translations",
            "Nova manual",
        )
        for row, title in zip(
            self.backend.retrieval["results"], titles, strict=True
        ):
            row["title"] = title
        self.score([-6, 4, -13])
        reply = self.turn("Find Nova 5.0 translations. Exclude 4.x builds.")
        self.assertEqual(
            [IDS[i] for i in (0, 2, 4)],
            [card["dataset_id"] for card in reply["search"]["cards"]],
        )
        self.assertEqual(2, reply["search"]["relevant_count"])
        self.assertEqual([-6, 4, -13], reply["search"]["rerank_scores"])
        exact = cues.version_exclusion("Find Nova 5.0 docs, not 4.2 builds")
        self.assertTrue(exact(titles[1]))
        self.assertFalse(exact(titles[3]))
        self.assertIsNone(
            cues.version_exclusion("Find translations, not 4.x builds")
        )

"""Check English prose and its language selection across the overview API."""

import json
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

from search.api.conversation import overview
from search.api.conversation.app import create_app as create_api
from search.api.conversation.overview.reply import _worker_payload
from search.api.conversation.public_replies import OverviewRequest
from search.api.shared.config import Settings
from search.web.app import create_app
from search.web.public_models import PublicOverviewSentence
from search.web.sessions import Sessions
from search.web.upstream import Upstream
from tests.api.conversation.test_overview import model_input, sentence
from tests.support.asgi_client import ASGITestClient
from tests.support.dataset_fixtures import IDS, KEY
from tests.support.web_support import ORIGIN, SETTINGS
from tests.website_backend.test_website_overview import LandUseFixture

DATASETS = [
    model_input(
        title="Harbor tide observations",
        description=(
            "Water level and temperature observations at the harbor. "
            "潮位紀錄提供 CSV。 The average water level was 12 m."
        ),
        coverage={"start": "2020", "end": "2022"},
        formats=["CSV", "ZIP", "URL"],
        file_years=[2020, 2022, 2024],
    ),
    model_input(title="港區潮位觀測 Ａ", formats=["PDF"]),
]


class EnglishSentenceTests(unittest.TestCase):
    def check(self, *items, datasets=DATASETS, question=False, **options):
        return overview.checked_sentences(
            {"sentences": list(items)},
            datasets,
            output_language="en",
            question=question,
            **options,
        )

    def test_cited_english_model_drafts_keep_original_titles(self):
        english = (
            "“Harbor tide observations” covers water level and temperature "
            "observations at the harbor from 2020 to 2022 in CSV."
        )
        chinese = "“港區潮位觀測 Ａ” provides PDF."
        self.assertEqual(
            [sentence(english, 1), sentence(chinese, 2)],
            self.check(
                sentence(english[:-1] + " [1].", 1),
                sentence(chinese, 2),
            ),
        )
        excerpt = sentence("“潮位觀測” provides PDF.", 2)
        self.assertEqual([excerpt], self.check(excerpt))

    def test_english_checks_keep_citations_and_claims_grounded(self):
        for draft in (
            sentence("Harbor tide observations provide CSV."),
            sentence("Harbor tide observations provide CSV.", 0),
            sentence("Harbor tide observations provide CSV.", 3),
            sentence("Harbor tide observations provide CSV (⑵).", 1),
            sentence("Harbor tide observations provide CSV.", 2),
            sentence("Harbor tide observations provide JSON.", 1),
            sentence("Harbor tide observations provide only CSV.", 1),
            sentence("Harbor tide observations cover 2020 to 2024.", 1),
            sentence(
                "Harbor tide observations include water levels in 2024.", 1
            ),
            sentence("Harbor tide observations are ongoing.", 1),
            sentence("Harbor tide observations provide 72 water levels.", 1),
            sentence(
                "Harbor tide observations provide seven water levels.", 1
            ),
            sentence("The average water level was 12 m.", 1),
            sentence("Harbor tide observations provide wind data.", 1),
            sentence("Harbor tide observations 潮位紀錄提供 CSV.", 1),
            sentence("“潮位紀錄” provides CSV.", 1),
            sentence("“港區潮位觀測 Ａ” provides CSV.", 1),
            sentence("Dataset 1 provides CSV.", 1),
            sentence("Please download the harbor tide observations.", 1),
        ):
            with self.subTest(draft=draft):
                self.assertEqual([], self.check(draft))
        self.assertEqual(
            [], self.check(sentence("Water level was 12 m.", 1), question=True)
        )

    def test_english_dates_preserve_precision_and_filename_provenance(self):
        datasets = [
            DATASETS[0] | {"coverage": {"start": "2020-06", "end": "2022-09"}}
        ]
        for draft in (
            "“Harbor tide observations” covers June 2020 through September "
            "2022, and filenames list 2024.",
            "“Harbor tide observations” includes water levels in June 2020.",
        ):
            with self.subTest(draft=draft):
                item = sentence(draft, 1)
                self.assertEqual([item], self.check(item, datasets=datasets))
        for draft in (
            "“Harbor tide observations” covers September 2020 through "
            "June 2022.",
            "“Harbor tide observations” includes water levels in "
            "September 2020.",
            "“Harbor tide observations” includes water levels in June 2024.",
        ):
            with self.subTest(draft=draft):
                self.assertEqual(
                    [], self.check(sentence(draft, 1), datasets=datasets)
                )

    def test_fallback_preserves_nested_curly_quotes_in_the_cited_title(self):
        title = "潮位觀測 “Harbor Station”"
        self.assertEqual(
            [sentence(f"Dataset “{title}” provides CSV.", 1)],
            self.check(
                datasets=[model_input(title=title, formats=["CSV"])],
                fill_from_metadata=True,
            ),
        )

    def test_an_english_sentence_with_a_long_title_reaches_the_reader(self):
        title = (
            "Hourly water levels, tidal currents, wave heights and surface "
            "temperatures recorded at the harbor stations of the northern, "
            "eastern and southern coasts, with calibration notes and station "
            "maintenance logs for every instrument"
        )
        claim = sentence(f"“{title}” provides CSV files.", 1)
        self.assertGreater(len(claim["text"]), 200)
        kept = self.check(
            claim, datasets=[model_input(title=title, formats=["CSV"])]
        )
        self.assertEqual([claim], kept)
        self.assertEqual(
            claim, PublicOverviewSentence.model_validate(kept[0]).model_dump()
        )

    def test_english_length_limit_includes_the_title(self):
        title = DATASETS[0]["title"]
        head = f"Dataset “{title}” provides"
        end = " CSV."
        full = head + " " * (400 - len(head + end)) + end
        self.assertEqual([sentence(full, 1)], self.check(sentence(full, 1)))
        self.assertEqual(
            [], self.check(sentence(full.replace(" CSV", "  CSV"), 1))
        )
        self.assertEqual([], self.check(sentence(head + " CSV", 1)))

    def test_generic_and_language_labelled_fallbacks(self):
        self.assertEqual(
            [
                sentence(
                    "Dataset “Harbor tide observations” provides CSV and ZIP.",
                    1,
                ),
                sentence("Dataset “港區潮位觀測 Ａ” provides PDF.", 2),
            ],
            self.check(fill_from_metadata=True),
        )
        self.assertEqual(
            [
                sentence(
                    "Chinese, English and Japanese dataset "
                    "“Harbor tide observations” provides CSV and ZIP.",
                    1,
                ),
                sentence("French dataset “港區潮位觀測 Ａ” provides PDF.", 2),
            ],
            self.check(
                fill_from_metadata=True,
                load_dataset_languages=lambda: {
                    1: ["zh-Hant-TW", "en-US", "EN", "ja", "xx"],
                    2: ["fr"],
                },
            ),
        )


class OverviewLanguageRoundTripTests(unittest.TestCase):
    def test_interface_or_submitted_request_selects_english(self):
        for query, locale in (
            ("找土地利用的 CSV 資料", "en"),
            ("Land use data in CSV", "zh-TW"),
            ("Land use data in CSV", None),
        ):
            with self.subTest(locale=locale):
                payload, reply, prompt = self.round_trip(query, locale)
                self.assertEqual("en", payload["output_language"])
                self.assertIn("Write the overview in English (en).", prompt)
                self.assertIn("at most 200 characters", prompt)
                self.assertEqual(
                    {
                        "status": "ok",
                        "sentences": [sentence(self.english_draft, 1)],
                    },
                    reply,
                )

    def test_resolved_topic_keeps_the_submitted_requests_language(self):
        request = OverviewRequest(
            query="土地利用",
            submitted_query="Land use data in CSV",
            locale="zh-TW",
            catalog_manifest_sha256="b" * 64,
            dataset_ids=IDS[:1],
        )
        self.assertEqual(
            {
                "query": "土地利用",
                "output_language": "en",
                "catalog_manifest_sha256": "b" * 64,
                "dataset_ids": IDS[:1],
            },
            _worker_payload(request),
        )

    def test_explicit_zh_tw_keeps_the_existing_fallback(self):
        payload, reply, prompt = self.round_trip(
            "找土地利用的 CSV 資料", "zh-TW", english=False
        )
        self.assertEqual("zh-TW", payload["output_language"])
        self.assertIn("Write the overview in Traditional Chinese", prompt)
        self.assertIn("under 80 characters", prompt)
        title = LandUseFixture.title.removesuffix(" (2026)")
        self.assertEqual(
            [sentence(f"資料集〈{title}〉提供 CSV、TXT、XLSX、ZIP。", 1)],
            reply["sentences"],
        )

    english_draft = (
        "“Water quality and multi-scale landscape metrics” provides CSV."
    )

    def round_trip(self, query, locale, *, english=True):
        with TemporaryDirectory() as temporary:
            key = Path(temporary) / "key"
            key.write_text(KEY + "\n")
            key.chmod(0o600)
            settings = Settings(
                "b" * 40, "b" * 64, key.parent, key, rerank_enabled=True
            )
            backend = LandUseFixture(settings)
            if query.isascii():
                backend.plan["topic"] = "Land use"
            if english:
                backend.planner.generate.return_value["visible_output"] = (
                    json.dumps(
                        {"sentences": [sentence(self.english_draft, 1)]}
                    )
                )
            api = create_api(settings, backend)
            web = replace(SETTINGS, key_file=key)
            async_client = httpx.AsyncClient
            transport = httpx.ASGITransport(app=api)
            with (
                ASGITestClient(
                    create_app(web, Upstream(web), Sessions())
                ) as client,
                patch(
                    "search.web.upstream.httpx.AsyncClient",
                    side_effect=lambda **options: async_client(
                        transport=transport, **options
                    ),
                ),
            ):
                headers = {"Origin": ORIGIN}
                token = client.post(
                    "/api/session", json={}, headers=headers
                ).json()["token"]
                headers["Authorization"] = "Bearer " + token
                turn = client.post(
                    "/api/turn",
                    json={"query": query, "version": 0},
                    headers=headers,
                )
                self.assertEqual(200, turn.status_code, turn.text)
                with patch.object(
                    overview, "sealed_bundle", return_value=backend.bundle
                ):
                    reply = client.post(
                        "/api/overview",
                        json={"version": 1, "locale": locale},
                        headers=headers,
                    )
        self.assertEqual(200, reply.status_code, reply.text)
        operation, payload, _ = backend.calls[-1]
        self.assertEqual("conversation_overview", operation)
        return (
            payload,
            reply.json()["overview"],
            backend.planner.generate.call_args.args[0],
        )

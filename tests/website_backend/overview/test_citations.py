"""Check language, sentence counts and the mapping of source ranks."""

from depositarai.api.conversation.app import _respond
from depositarai.api.conversation.overview.sentences import checked_sentences
from depositarai.api.conversation.wire.public_replies import (
    OVERVIEW_COUNTS_HEADER,
    OverviewRequest,
    OverviewResponse,
)
from depositarai.api.shared.admission import FairQueue
from depositarai.http_server.app_events import OverviewEvent
from depositarai.website_backend.boundary import problem
from depositarai.website_backend.turn import queue_overview
from depositarai.website_backend.upstream import _overview_counts
from tests.support.dataset_fixtures import IDS
from tests.support.overview_fixtures import dataset, draft

from .fixtures import OverviewUpstream
from .pending import PendingOverviewFixture


class BusyOverviewTests(PendingOverviewFixture):
    def test_wrong_language_survives_the_header_round_trip(self):
        sentences, counts = checked_sentences(
            [draft(1, "covers 綠島溪流的水溫")],
            [dataset()],
            "water",
            english=True,
        )
        value = OverviewResponse(
            status="ok", sentences=sentences, revision="b" * 40
        )
        value._sentence_counts = counts
        response = _respond(value, {})
        self.assertEqual(
            {"metadata_fallback": 1, "wrong_language": 1},
            _overview_counts(response[OVERVIEW_COUNTS_HEADER]),
        )
        self.assertEqual(
            {
                "status": "ok",
                "sentences": sentences,
                "revision": "b" * 40,
                "timing_ms": {},
            },
            response.data,
        )

    def test_untrusted_or_absent_counts_stay_unknown(self):
        for header in (
            None,
            "broken",
            '{"private":1}',
            '{"kept":true}',
            '{"kept":-1}',
            '{"kept":65536}',
            '{"kept":"text"}',
            '{"kept":1' + " " * 256 + "}",
        ):
            self.assertIsNone(_overview_counts(header))
        self.assertEqual({"kept": 1}, _overview_counts('{"kept":1}'))

    async def test_summary_outcomes_do_not_need_the_new_header(self):
        request = OverviewRequest(
            query="找氣候資料",
            catalog_manifest_sha256="b" * 64,
            dataset_ids=IDS[:2],
        )
        for status in ("none", "unavailable"):
            upstream = OverviewUpstream(None)
            upstream.sentences = OverviewResponse(
                status=status, sentences=[], revision="b" * 40
            )
            event = OverviewEvent("r", "s", 1)
            await queue_overview(
                self.pending(request),
                1,
                upstream,
                FairQueue(1),
                problem,
                event,
            )
            self.assertEqual(status, event.outcome)
            self.assertIsNone(event.sentence_counts)

    async def test_field_is_opt_in_and_follows_the_remapped_rank(self):
        request = OverviewRequest(
            query="Water",
            catalog_manifest_sha256="b" * 64,
            dataset_ids=[IDS[0], IDS[2]],
        )
        upstream = OverviewUpstream(None)
        upstream.sentences = OverviewResponse(
            status="ok",
            revision="b" * 40,
            output_language="en",
            sentences=[
                {
                    "text": "River levels",
                    "sources": [2],
                    "field": "column",
                    "resource_id": IDS[1],
                }
            ],
        )
        for opted_in in (False, True):
            options = {"include_fields": True} if opted_in else {}
            reply = await queue_overview(
                self.pending(request, tuple(IDS[:3])),
                1,
                upstream,
                FairQueue(1),
                problem,
                OverviewEvent("r", "s", 1),
                **options,
            )
            expected = {"text": "River levels", "sources": [3]}
            if opted_in:
                expected.update(field="column", resource_id=IDS[1])
            self.assertEqual([expected], reply.data["overview"]["sentences"])
            self.assertEqual(
                "en" if opted_in else None,
                reply.data["overview"].get("output_language"),
            )

    async def test_missing_or_unrelated_card_ranks_fail_closed(self):
        for query, ids in (("Coastal surveys", ()), ("沿岸調查", (IDS[1],))):
            with self.subTest(query=query):
                request = OverviewRequest(
                    query=query,
                    catalog_manifest_sha256="b" * 64,
                    dataset_ids=[IDS[0]],
                )
                session = self.pending(request, ids)
                upstream = OverviewUpstream(None)
                reply = await queue_overview(
                    session,
                    1,
                    upstream,
                    FairQueue(1),
                    problem,
                    OverviewEvent("r", "s", 1),
                )
                self.assertEqual(409, reply.status_code)
                self.assertEqual([], upstream.overviews)

    async def test_reordered_sources_are_not_cited_under_the_wrong_ranks(self):
        request = OverviewRequest(
            query="Coastal surveys",
            catalog_manifest_sha256="b" * 64,
            dataset_ids=IDS[:2],
        )
        session = self.pending(request, tuple(reversed(IDS[:2])))
        upstream = OverviewUpstream(None)
        reply = await queue_overview(
            session,
            1,
            upstream,
            FairQueue(1),
            problem,
            OverviewEvent("r", "s", 1),
        )
        self.assertEqual(409, reply.status_code)
        self.assertEqual([], upstream.overviews)

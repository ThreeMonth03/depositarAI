"""Check which searches can be summarized and what the page receives."""

from unittest.mock import patch

from depositarai.api.conversation.wire.public_replies import OverviewResponse
from depositarai.api.conversation.wire.turn_plan import executed_plan
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.http_server.app_events import AppEventSink
from depositarai.website_backend.upstream import UpstreamError
from tests.support.web_support import ORIGIN, plain_search

from .browser import OverviewFixture


class WebOverviewTests(OverviewFixture):
    def test_latest_turn_relevant_cards_are_summarized_once(self):
        self.assertEqual(200, self.turn().status_code)
        response = self.overview()
        self.assertEqual(200, response.status_code, response.text)
        self.assertEqual(
            {
                "version": 1,
                "overview": {
                    "status": "ok",
                    "sentences": [
                        {"text": "氣候觀測涵蓋 2020 年。", "sources": [1, 2]}
                    ],
                },
            },
            response.json(),
        )
        cards = self.result.search.cards
        self.assertEqual(
            [
                {
                    "query": "找氣候資料",
                    "catalog_manifest_sha256": "b" * 64,
                    # Only the relevant prefix, in card order.
                    "dataset_ids": [cards[0].dataset_id, cards[1].dataset_id],
                }
            ],
            self.upstream.overviews,
        )
        with patch.object(AppEventSink, "submit") as submit:
            again = self.overview()
        submit.assert_not_called()
        self.assertEqual(409, again.status_code)
        self.assertEqual("overview_unavailable", again.json()["error"]["code"])
        self.assertEqual(1, len(self.upstream.overviews))
        self.assertEqual(1, self.store.get(self.token).version)

    def test_a_follow_up_is_summarized_with_the_text_that_ranked_it(self):
        self.turn()
        first = self.result
        topic = first.state.topic
        csv = first.state.updated(
            {"formats": {"include": ["CSV"], "exclude": []}}
        )
        urban = first.state.updated({"topic": "都市氣候"})
        ranked = "高雄 都市氣候"
        for version, (message, state, action, ranking, sent) in enumerate(
            (
                ("只要 CSV", csv, "refine", None, topic),
                ("只看都市的", urban, "refine", None, "都市氣候"),
                ("類似第一筆的", first.state, "refine", None, topic),
                ("高雄的呢", urban, "refine", ranked, ranked),
                # A new search always sends its message.
                (
                    "都市氣候的 CSV",
                    urban,
                    "new_search",
                    None,
                    "都市氣候的 CSV",
                ),
                ("高雄都市氣候", urban, "new_search", ranked, "高雄都市氣候"),
            ),
            1,
        ):
            with self.subTest(message=message):
                self.store.get(self.token).state = first.state
                plan = executed_plan(first.state, state, action)
                self.upstream.result = first.model_copy(
                    update={
                        "state": state,
                        "plan": plan,
                        "ranking_query": ranking,
                    }
                )
                self.assertEqual(200, self.turn(version, message).status_code)
                self.assertEqual(200, self.overview(version + 1).status_code)
                request = self.upstream.overviews[-1]
                self.assertEqual(sent, request["query"])
                self.assertEqual(
                    None if sent == message else message,
                    request.get("submitted_query"),
                )

    def test_a_search_with_a_notice_keeps_the_place_that_it_prefers(self):
        # The notice answers the message, so the summary is about the topic.
        self.turn()
        self.upstream.result = self.result.model_copy(
            update={
                "followup_notice": "本站不提供數值。",
                "ranking_query": "臺北 雨量",
            }
        )
        self.assertEqual(200, self.turn(1, "臺北的雨量是多少").status_code)
        self.assertEqual(200, self.overview(2).status_code)
        self.assertEqual("臺北 雨量", self.upstream.overviews[-1]["query"])

    def test_only_the_latest_turn_version_can_be_summarized(self):
        self.turn()
        self.turn(version=1, query="改成 2024 年")
        for version in (1, 3, 0):
            with self.subTest(version=version):
                code = 409 if version else 422
                self.assertEqual(code, self.overview(version).status_code)
        self.assertEqual(200, self.overview(2).status_code)

    def test_an_unanswered_file_question_preserves_the_search(self):
        self.turn().raise_for_status()
        self.upstream.result = TurnResponse(
            status="rejected",
            reason="file_contents_unavailable",
            message="The file is unavailable.",
            revision=self.result.revision,
            state=self.result.state,
        )
        self.turn(1, "Show the first row").raise_for_status()
        self.turn(2, "Which one is newest?").raise_for_status()
        self.assertEqual(
            self.upstream.calls[-1]["previous_search"],
            self.result.retrieval_text.model_dump(),
        )

    def test_plain_search_replaces_the_previous_card_order(self):
        self.turn().raise_for_status()
        self.upstream.result = TurnResponse(
            status="degraded",
            message="Plain search",
            search=plain_search(),
            state=self.result.state,
            revision=self.result.revision,
        )
        self.turn(1, "Rain").raise_for_status()
        self.turn(2, "The first one").raise_for_status()
        self.assertFalse(self.upstream.calls[-1].get("previous_dataset_ids"))

    def test_turns_without_relevant_results_have_no_overview(self):
        for change in (
            {"relevant_count": 0},
            {"relevant_count": None},
        ):
            with self.subTest(change=change):
                self.upstream.result = self.result.model_copy(
                    update={
                        "search": self.result.search.model_copy(update=change)
                    }
                )
                version = self.store.get(self.token).version
                self.assertEqual(200, self.turn(version).status_code)
                self.assertEqual(409, self.overview(version + 1).status_code)
        self.upstream.result = self.result.model_copy(update={"search": None})
        self.assertEqual(200, self.turn(2).status_code)
        self.assertEqual(409, self.overview(3).status_code)
        self.assertEqual([], self.upstream.overviews)

    def test_other_sessions_or_missing_tokens_cannot_summarize(self):
        self.turn()
        other = self.client.post(
            "/api/session", json={}, headers={"Origin": ORIGIN}
        ).json()["token"]
        for headers, code in (
            ({"Origin": ORIGIN, "Authorization": "Bearer " + other}, 409),
            ({"Origin": ORIGIN}, 401),
            ({**self.headers, "Origin": ORIGIN + ".evil"}, 403),
        ):
            with self.subTest(code=code):
                self.assertEqual(
                    code, self.overview(headers=headers).status_code
                )
        self.assertEqual([], self.upstream.overviews)

    def test_upstream_failure_is_reported_and_not_retried(self):
        self.turn()
        self.upstream.overview_error = UpstreamError()
        failed = self.overview()
        self.assertEqual(503, failed.status_code)
        self.assertEqual(
            "upstream_unavailable", failed.json()["error"]["code"]
        )
        self.assertEqual(409, self.overview().status_code)
        # The search session itself continues.
        self.assertEqual(200, self.turn(1, "改成 2024 年").status_code)

    def test_unavailable_or_empty_overviews_have_distinct_results(self):
        self.turn()
        self.upstream.sentences = OverviewResponse(
            status="none", sentences=[], revision="b" * 40
        )
        response = self.overview()
        self.assertEqual(200, response.status_code)
        self.assertEqual("none", response.json()["overview"]["status"])
        self.turn(1)
        self.upstream.sentences = OverviewResponse(
            status="unavailable", sentences=[], revision="b" * 40
        )
        self.assertEqual(503, self.overview(2).status_code)

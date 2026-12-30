"""Check how counts become lists and survive changes to the catalog."""

import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
)
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.conversation.wire.types import SearchState, TurnRequest
from depositarai.api.shared.stages import capture_stages
from tests.api.conversation.fixtures.catalog_counts import (
    BROWSE,
    CatalogCase,
    answer,
)


class CatalogQuestions(CatalogCase):
    def test_count_reply_is_the_current_list_in_one_turn(self):
        from depositarai.website_backend.sessions import Session
        from depositarai.website_backend.turn import _project_result, _settle

        self._titles(["water quality"] * 5)
        self.backend.plan = {"kind": "count", "topic": "water quality"}
        question = TurnRequest(
            query="How many datasets are about water quality?", top_k=2
        )
        reply = asyncio.run(self.engine.turn(question, "test"))
        self.assertEqual("catalog_count", reply.reason)
        self.assertIsNotNone(reply.search)
        self.assertEqual(2, len(reply.search.cards))
        self.assertTrue(reply.search.more_relevant)
        self.assertIn("5 datasets match", reply.followup_notice)
        self.assertEqual(reply.state, reply.count_selection.scope)
        self.assertEqual(reply.state, reply.plan.apply(question.state))
        session = Session(expires=1)
        _settle(
            session,
            type(reply).model_validate_json(reply.model_dump_json()),
            question,
        )
        self.assertEqual(1, session.version)
        self.assertEqual(reply.state, session.state)
        self.assertEqual(reply.count_selection, session.current_count)
        self.assertEqual(
            reply.count_selection, session.saved_search(1).count_selection
        )
        result = _project_result(session, reply)
        self.assertNotIn("count_selection", result)
        self.assertNotIn("count_version", result)
        self.assertEqual(reply.followup_notice, result["followup_notice"])

    def test_contract_controls_count_before_the_index_is_read_again(self):
        from depositarai.api.conversation.app import Turn, _respond
        from depositarai.api.conversation.execute import browse
        from depositarai.api.conversation.wire.older_websites import (
            TURN_CONTRACT_HEADER,
        )
        from depositarai.transport.version import SUPPORTED_CONTRACTS
        from depositarai.website_backend.sessions import Session
        from depositarai.website_backend.turn import _project_result, _settle

        self.backend.plan = {"kind": "count"}
        question = TurnRequest(query="How many datasets?")
        for version in SUPPORTED_CONTRACTS:
            with self.subTest(version=version):
                view = Turn()
                view.engine = self.engine
                headers = {TURN_CONTRACT_HEADER: str(version)}
                view.request = SimpleNamespace(headers=headers)
                with patch(
                    f"{BROWSE}._selected_search",
                    wraps=browse._selected_search,
                ) as listing:
                    reply = asyncio.run(
                        view.run_turn(question, "test", (None, None, None))
                    )
                self.assertEqual(version >= 40, listing.called)
                data = _respond(reply, headers).data
                received = TurnResponse.model_validate(data)
                session = Session(expires=1)
                _settle(session, received, question)
                page = _project_result(session, received)
                self.assertEqual(1, session.version)
                if version >= 40:
                    self.assertTrue(page["search"]["cards"])
                    self.assertEqual(
                        received.count_selection, session.current_count
                    )
                    continue
                self.assertIsNone(data["search"])
                self.assertIsNone(data["plan"])
                self.assertEqual(
                    "The catalog has 5 datasets.", data["message"]
                )
                self.assertEqual(SearchState(), session.state)
                self.assertEqual(version == 39, "count_selection" in data)
                self.assertNotIn("count_selection", page)
                if version == 39:
                    self.assertTrue(page["catalog_count"])

    def test_final_eligibility_failure_keeps_only_the_answer(self):
        self.backend.plan = {"kind": "count"}
        with (
            patch(
                "depositarai.api.conversation.execute.answer.withdrawn_page"
            ) as check,
            capture_stages(True) as trace,
        ):
            check.side_effect = lambda turn, _: turn.response(
                "unavailable", "Unavailable"
            )
            reply = self.run_turn(query="How many datasets?")
        check.assert_called_once()
        self.assertIsNone(reply.search)
        self.assertIsNone(reply.plan)
        self.assertEqual("The catalog has 5 datasets.", reply.message)
        self.assertNotIn("Commit", trace.turn_data()["planning"])

    def test_listing_error_keeps_the_answer_without_a_commit(self):
        self.backend.plan = {"kind": "count"}
        with patch(f"{BROWSE}._selected_search", side_effect=OSError):
            reply = self.run_turn(query="How many datasets?")
        self.assertEqual("The catalog has 5 datasets.", reply.message)
        self.assertIsNone(reply.search)
        self.assertIsNone(reply.plan)

    def test_failed_listing_keeps_the_count_and_previous_state(self):
        self.backend.plan = {"kind": "count"}
        state = SearchState(topic="water")
        with patch(f"{BROWSE}._selected_search", return_value=None) as listing:
            reply = self.run_turn(
                query="How many datasets in the whole catalog?", state=state
            )
        listing.assert_called_once()
        self.assertEqual("catalog_count", reply.reason)
        self.assertEqual("The catalog has 5 datasets.", reply.message)
        self.assertEqual(state, reply.state)
        self.assertIsNone(reply.plan)
        self.assertIsNone(reply.search)

    def test_a_later_question_keeps_the_count_in_history(self):
        from depositarai.website_backend.sessions import Session
        from depositarai.website_backend.turn import _settle

        session = Session(expires=1)
        question = TurnRequest(query="How many datasets?")
        _settle(session, self.ask(question.query), question)
        self.assertIsNotNone(session.saved_search(1).count_selection)
        self.backend.plan = {"kind": "new_search", "topic": "water"}
        later = TurnRequest(query="water")
        _settle(session, self.run_turn(query=later.query), later)
        self.assertIsNone(session.saved_search(2).count_selection)
        self.assertIsNone(session.pending_count)
        self.assertIsNotNone(session.saved_search(1).count_selection)

    def test_count_page_has_no_summary_offer(self):
        from depositarai.website_backend.sessions import Session
        from depositarai.website_backend.turn import _project_result, _settle

        query = "How many datasets are there?"
        result = self.ask(query)
        session = Session(expires=1)
        _settle(session, result, TurnRequest(query=query))
        self.assertTrue(session.state.browse)
        self.assertIsNone(session.overview)
        self.assertNotIn("catalog_count", _project_result(session, result))
        self.assertFalse(session.can_overview(session.version))

    def test_opening_a_count_keeps_the_ranked_search_of_the_same_topic(self):
        from depositarai.website_backend.sessions import Session
        from depositarai.website_backend.turn import _settle

        self._titles(["water"] * 5)
        session = Session(expires=1)
        self.backend.plan = {"kind": "new_search", "topic": "water"}
        search = TurnRequest(query="water")
        ranked = self.run_turn(**search.model_dump())
        _settle(session, ranked, search)
        self.assertEqual("water", session.state.topic)
        question = TurnRequest(
            query="How many of these are there?", state=session.state
        )
        count = self.ask(question.query, state=session.state)
        _settle(session, count, question)
        saved = session.saved_search(2)
        opening = ConditionEditRequest(
            state=session.state,
            edit={"op": "restore", "state": saved.state},
            count_selection=saved.count_selection,
        )
        page = asyncio.run(self.engine.turn(opening, "page"))
        _settle(session, page, opening)
        self.assertEqual(ranked.state, page.state)
        self.assertEqual(answer(count), page.followup_notice)
        first = session.saved_search(1)
        self.assertIsNone(first.count_selection)
        self.assertEqual(ranked.retrieval_text, first.retrieval_text)
        self.assertEqual(
            saved.count_selection, session.saved_search(3).count_selection
        )

    def test_withdrawal_keeps_load_more_on_the_same_list(self):
        count = self.ask("How many datasets?")
        page = self.expand_count(count, withdraw=True)
        self.assertEqual(answer(count), page.followup_notice)
        self.assertEqual(5, len(page.search.cards))

    def test_count_opens_exact_records_in_both_languages(self):
        self.rows[1]["resource_declared_formats"] = [""]
        self.rows[2]["publisher"] = ["Bay Lab"]
        self.bundle.documents[2]["organization_id"] = "bay"
        self.engine.search.facets.bundle = replace(self.bundle)
        self.rows[0]["temporal"] = {"start": "2019", "end": "2019"}
        self.rows[1]["temporal"] = {"start": None, "end": None}
        self._titles(["air quality", "air", "空氣品質", "quality of air"])
        self.backend.translation = {"topic_zh": "空氣品質"}
        self.backend.english = {"topic_en": ["air quality"]}
        for en, zh, indices, topics in (
            ("How many datasets have CSV?", "有幾筆 CSV 資料集？", [2], None),
            (
                "How many datasets in 2020?",
                "2020 年有幾筆資料集？",
                [2, 3, 4],
                None,
            ),
            (
                "How many datasets in Tainan?",
                "台南有幾筆資料集？",
                [0, 2, 3, 4],
                None,
            ),
            (
                "How many datasets published by Bay Lab?",
                "Bay Lab 發布了幾筆資料集？",
                [2],
                None,
            ),
            (
                "How many “air quality” datasets?",
                "「空氣品質」有幾筆資料集？",
                [0, 2],
                ("air quality", "空氣品質"),
            ),
        ):
            for lang, query in enumerate((en, zh)):
                with self.subTest(query=query):
                    count = self.ask(
                        query,
                        topic=topics[lang] if topics else None,
                        roles={} if topics else {"1": "include"},
                    )
                    page = (
                        self.expand_count(count) if len(indices) > 1 else count
                    )
                    self.assertEqual(
                        count.followup_notice, page.followup_notice
                    )
                    self.assertCountEqual(
                        [
                            self.bundle.documents[i]["dataset_id"]
                            for i in indices
                        ],
                        [card.dataset_id for card in page.search.cards],
                    )

    def test_count_expansion_keeps_both_scopes_and_excludes_unknowns(self):
        self._titles(["water"] * 5)
        self.rows[0]["resource_declared_formats"] = [""]
        state = SearchState.model_validate(
            {"topic": "water", "formats": {"include": ["PDF"]}}
        )
        count = self.ask(
            "How many of these are in Tainan?",
            roles={"1": "include"},
            state=state,
        )
        self.assertIn("2 datasets match", answer(count))
        self.assertIn("1 more can’t be checked", answer(count))
        page = self.expand_count(count)
        self.assertEqual(state.formats, page.state.formats)
        self.assertEqual("county:67000", page.state.place)
        self.backend.plan = {"kind": "refine", "roles": {"1": "include"}}
        later = self.run_turn(query="only 2020", state=page.state)
        self.assertEqual(state.formats, later.state.formats)
        self.assertEqual(page.state.place, later.state.place)
        self.assertEqual("2020", later.state.time.start)
        self.assertCountEqual(
            [self.bundle.documents[i]["dataset_id"] for i in (3, 4)],
            [card.dataset_id for card in page.search.cards],
        )

    def test_open_refuses_an_unchecked_area(self):
        count = self.ask(
            "How many datasets in Tainan?", roles={"1": "include"}
        )
        selection = count.count_selection
        request = ConditionEditRequest(
            state=count.state,
            edit={"op": "restore", "state": selection.scope},
            count_selection=selection,
        )
        with patch(f"{BROWSE}.area_members", side_effect=ValueError):
            page = asyncio.run(self.engine.turn(request, "page"))
        self.assertEqual("unavailable", page.status)
        self.assertIsNone(page.search)

    def test_open_refuses_a_changed_withdrawal_set_beyond_the_page(self):
        count = self.ask("How many datasets?")
        selection = count.count_selection
        request = ConditionEditRequest(
            state=count.state,
            edit={"op": "restore", "state": selection.scope},
            count_selection=selection,
            top_k=1,
        )
        # The new withdrawal is outside the page, but changes its total.
        withdrawn = self.bundle.documents[0]["dataset_id"]
        with patch(
            f"{BROWSE}.withdrawals",
            side_effect=[
                SimpleNamespace(ids=set()),
                SimpleNamespace(ids={withdrawn}),
            ],
        ):
            page = asyncio.run(self.engine.turn(request, "page"))
        self.assertEqual("unavailable", page.status)
        self.assertIsNone(page.search)

    def test_a_text_count_does_not_replace_the_current_count_page(self):
        from depositarai.website_backend.sessions import Session
        from depositarai.website_backend.turn import _settle

        session = Session(expires=1)
        first = TurnRequest(query="How many datasets?")
        page = self.ask(first.query)
        _settle(session, page, first)
        self.assertTrue(session.previous_dataset_ids)
        question = TurnRequest(
            query="How many volcano datasets?", state=session.state
        )
        text = self.ask(question.query, state=session.state, topic="volcano")
        self.assertIsNone(text.count_selection)
        _settle(session, text, question)
        self.assertEqual(session.version, 2)
        self.assertEqual(session.state, page.state)
        self.assertEqual(session.current_count, page.count_selection)
        self.assertEqual(
            session.previous_dataset_ids,
            tuple(card.dataset_id for card in page.search.cards),
        )

    def test_group_and_page_share_the_later_catalog_read(self):
        self.backend.plan = {"kind": "top_publisher"}
        for row, name in zip(
            self.rows, ("East",) * 3 + ("West",) * 2, strict=True
        ):
            row["publisher"] = [name]
        removed = self.bundle.documents[0]["dataset_id"]
        with patch(
            f"{BROWSE}.withdrawals",
            side_effect=[SimpleNamespace(ids=set())] * 2
            + [SimpleNamespace(ids={removed})] * 6,
        ):
            page = self.run_turn(
                query="Which publisher has the most datasets?"
            )
        self.assertEqual(4, len(page.search.cards))
        self.assertFalse(page.search.more_relevant)
        self.assertIn("4 datasets", answer(page))
        self.assertIn("East, West (2 each)", answer(page))

    def test_last_match_withdrawn_before_listing(self):
        self._titles(["water"])
        self.backend.plan = {"kind": "count", "topic": "water"}
        removed = self.bundle.documents[0]["dataset_id"]
        with patch(
            f"{BROWSE}.withdrawals",
            side_effect=[SimpleNamespace(ids=set())] * 2
            + [SimpleNamespace(ids={removed})] * 6,
        ):
            page = self.run_turn(query="How many water datasets?")
        self.assertIsNone(page.search)
        self.assertIsNone(page.count_selection)
        self.assertIn("No dataset matches", answer(page))

    def test_one_scan_for_the_group_and_cards(self):
        from depositarai.api.conversation.execute import browse

        with patch.object(
            browse, "_candidates", wraps=browse._candidates
        ) as scan:
            page = self.ask("Which years are covered?", "years")
        self.assertIn("2020", answer(page))
        scan.assert_called_once()

    def test_group_and_failed_translation_survive_repeat_and_restore(self):
        self._titles(["water"] * 5)
        self.backend.fail = "conversation_translate"
        for row in self.rows:
            row["publisher"] = ["East"]
        for kind, query, locale in (
            (
                "top_publisher",
                "Which publisher has the most water data?",
                "en",
            ),
            ("years", "Which years cover water datasets?", "zh-TW"),
        ):
            with self.subTest(kind=kind):
                page = self.ask(query, kind, "water", locale=locale)
                self.expand_count(page)
                saved = TurnResponse.model_validate_json(
                    page.model_dump_json()
                )
                self.rows[0]["temporal"] = {"start": "2018", "end": "2018"}
                self.rows[0]["publisher"] = ["West"]
                restored = ConditionEditRequest(
                    state=SearchState(topic="rain"),
                    edit={"op": "restore", "state": saved.state},
                    count_selection=saved.count_selection,
                )
                reply = asyncio.run(self.engine.turn(restored, "restore"))
                self.assertIn(
                    "East (4)" if kind == "top_publisher" else "2018",
                    answer(reply),
                )
                self.assertIn(
                    "only they were counted" if locale == "en" else "無法翻譯",
                    answer(reply),
                )

    def test_filter_after_count_keeps_the_index_translation(self):
        from depositarai.website_backend.sessions import Session, Sessions
        from depositarai.website_backend.turn import _settle
        from depositarai.website_backend.user_turn import (
            upstream_turn,
            user_turn,
        )

        self._titles(["water quality", "水質"])
        self.backend.translation = {"topic_zh": "水質"}
        self.backend.plan = {"kind": "new_search", "topic": "water quality"}
        session = Session(expires=1)
        initial = TurnRequest(query="water quality")
        _settle(session, self.run_turn(query=initial.query), initial)
        question = TurnRequest(query="How many of these?", state=session.state)
        count = self.ask(question.query, state=session.state)
        _settle(session, count, question)
        edit = upstream_turn(
            user_turn(
                {
                    "version": 2,
                    "edit": {
                        "op": "add",
                        "value": {
                            "group": "formats_include",
                            "values": ["PDF"],
                            "mode": "any",
                        },
                    },
                }
            ),
            session,
            Sessions(),
            {"reference_time": "2026-01-01T00:00:00Z", "timezone": "UTC"},
        )
        self.backend.calls.clear()
        asyncio.run(self.engine.turn(edit, "filter"))
        retrieval = next(
            p for op, p, _ in self.backend.calls if op == "retrieve"
        )
        self.assertEqual("water quality", retrieval["query"])
        self.assertEqual(["水質"], retrieval["alternates"])

    def test_page_and_total_share_the_later_catalog_read(self):
        self.backend.plan = {"kind": "count"}
        withdrawn = self.bundle.documents[0]["dataset_id"]
        later = replace(
            self.bundle,
            documents=self.bundle.documents[:-1],
            manifest_sha256="c" * 64,
        )
        with (
            patch(f"{BROWSE}.sealed_bundle", side_effect=[self.bundle, later]),
            patch(
                f"{BROWSE}.withdrawals",
                side_effect=[SimpleNamespace(ids=set())] * 2
                + [SimpleNamespace(ids={withdrawn})] * 3,
            ),
        ):
            page = self.run_turn(query="How many datasets?")
        self.assertEqual("The catalog has 3 datasets.", page.followup_notice)
        self.assertEqual("c" * 64, page.search.catalog_manifest_sha256)
        self.assertCountEqual(
            [row["dataset_id"] for row in later.documents[1:]],
            [card.dataset_id for card in page.search.cards],
        )

    def test_withdrawal_change_invalidates_the_whole_answer(self):
        with patch(
            f"{BROWSE}.withdrawals",
            side_effect=[
                SimpleNamespace(ids=set()),
                SimpleNamespace(ids={self.bundle.documents[0]["dataset_id"]}),
            ],
        ):
            self.backend.plan = {"kind": "count"}
            reply = self.run_turn(query="How many datasets?")
        self.assertEqual("unavailable", reply.status)
        self.assertIsNone(reply.search)
        self.assertIn("can’t be counted", answer(reply))
        self.assertIn("try again", answer(reply))

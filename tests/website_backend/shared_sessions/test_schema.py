"""Check stored session versions and the history of previous searches."""

import json
import unittest
from contextlib import nullcontext
from unittest import mock

from depositarai.api.conversation.wire.public_replies import OverviewRequest
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.conversation.wire.types import (
    CountSelection,
    SearchState,
    TurnRequest,
)
from depositarai.api.retrieval.schemas import RetrievalText
from depositarai.website_backend import sessions
from depositarai.website_backend.public_models import PublicSearch
from depositarai.website_backend.sessions import (
    Session,
    SessionError,
    decode_session,
)
from depositarai.website_backend.sessions import encode_session as _encode
from tests.support.web_support import SEARCH_PLAN, plain_search


class SessionSchemaTests(unittest.TestCase):
    def test_public_suggestions_and_invalid_counts(self):
        group = {"formats": {"include": ["CSV"]}}
        suggestion = {"group": "formats_include", "count": 6}
        reply = TurnResponse.model_validate(
            {
                "status": "ok",
                "message": "Example",
                "state": {"topic": "氣候", **group},
                "revision": "b" * 40,
                "plan": SEARCH_PLAN,
                "search": {
                    **plain_search().model_dump(),
                    "parsed_conditions": group,
                    "applied_conditions": group,
                    "filter_scope": "index_prefilter",
                    "filter_suggestions": [suggestion],
                },
            }
        )
        search = reply.model_dump()["search"]
        public = PublicSearch.model_validate(search).model_dump()
        self.assertEqual([suggestion], public["filter_suggestions"])
        for invalid in (
            [{**suggestion, "count": 0}],
            [{**suggestion, "group": "formats_exclude"}],
            [suggestion, suggestion],
            [{**suggestion, "count": 10001}],
            [{**suggestion, "group": "all"}, suggestion],
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                TurnResponse.model_validate(
                    {
                        **reply.model_dump(),
                        "search": {**search, "filter_suggestions": invalid},
                    }
                )

    def test_the_size_limit_counts_bytes(self):
        session = Session(1, message="水" * 512)
        size = len(_encode(session))
        self.assertGreater(size, 3 * 512)
        for limit in (size, size - 1):
            with (
                self.subTest(limit=limit),
                mock.patch.object(sessions, "MAX_SESSION_STATE_BYTES", limit),
                nullcontext()
                if limit == size
                else self.assertRaisesRegex(ValueError, "its reserved size"),
            ):
                _encode(session)

    def test_everything_the_next_turn_needs_survives_a_stored_record(self):
        first = "00000000-0000-0000-0000-000000000001"
        second = "00000000-0000-0000-0000-000000000002"
        box = "bbox:121.5000000,25.0000000,121.6000000,25.1000000"
        states = (
            # The words of the planner stay what the user searched for.
            SearchState(topic="Keep", formats={"exclude": ["TIFF"]}),
            SearchState(topic="ＣＬＥＡＲ", language={"include": ["英文"]}),
            SearchState(
                topic="公車站牌",
                place_anchor={"key": "near:67000360", "source": "turn"},
            ),
            SearchState(browse=True).with_place("region:北部", source=None),
            SearchState(browse=True).with_place("region:北部", source="map"),
            SearchState(browse=True).with_place(box, source=None),
        )
        for state in states:
            with self.subTest(state=state):
                saved = Session(
                    0,
                    owner="a" * 64,
                    state=state,
                    retrieval_text=RetrievalText(
                        query="河川水質", search_words="溪流"
                    ),
                    version=3,
                    has_previous_results=True,
                    previous_dataset_ids=(first, second),
                    focused_dataset_id=second,
                    record_question="這份檔案有多大？",
                    message="找河川水質，不要 PDF",
                    overview=OverviewRequest(
                        query="河川水質",
                        catalog_manifest_sha256="b" * 64,
                        dataset_ids=[first],
                        confirmed_sources=[1],
                    ),
                    overview_version=3,
                    snapshot_id="1" * 32,
                )
                self.assertEqual(saved, decode_session(_encode(saved)))

    def test_history_is_bounded_by_count_and_encoded_bytes(self):
        session = Session(0)
        for n in range(1, 8):
            session.advance_turn()
            session.state = SearchState(topic=f"{n}" + "水" * 200)
            session.message = "Only the current message"
            session.retrieval_text = RetrievalText(query=session.state.topic)
            session.remember_search()
        raw = _encode(session)
        self.assertEqual([3, 4, 5, 6, 7], [s.version for s in session.history])
        self.assertEqual(session, decode_session(raw))
        for search in json.loads(raw)["history"]:
            self.assertEqual(
                {"version", "state", "retrieval_text"}, search.keys()
            )
        with mock.patch.object(
            sessions, "MAX_SESSION_STATE_BYTES", len(raw) - 1
        ):
            trimmed = decode_session(_encode(session))
        self.assertEqual([4, 5, 6, 7], [s.version for s in trimmed.history])
        self.assertEqual(session, trimmed)
        self.assertEqual(7, trimmed.version)
        with self.assertRaises(SessionError):
            trimmed.saved_search(3)

    def test_only_topics_from_saved_searches_go_to_the_planner(self):
        session = Session(1)
        for version, topic in enumerate(
            ("bus", "bird", "bus", "公車", "河" * 300, "cycle"), 1
        ):
            session.version = version
            session.state = SearchState(topic=topic)
            session.remember_search()
        self.assertEqual(
            ["河" * 128, "公車", "bus", "bird"],
            session.previous_turn()["earlier_topics"],
        )
        self.assertEqual(3, session.earlier_searches()[2].version)
        # Other filters for the same topic are no other choice.
        session.state = SearchState(
            topic="cycle", formats={"include": ["CSV"]}
        )
        self.assertEqual(4, len(session.earlier_searches()))
        session.history = ()
        turn = TurnRequest(
            query="What is it?", state=session.state, **session.previous_turn()
        )
        self.assertNotIn("earlier_topics", turn.model_dump())

    def test_repeat_replaces_the_saved_search_and_deletion_stops_history(self):
        session = Session(0, state=SearchState(topic="rain"))
        for _ in range(2):
            session.advance_turn()
            session.remember_search()
        self.assertEqual([2], [item.version for item in session.history])
        session.deletion_status = "deleted"
        session.advance_turn()
        session.state = SearchState(topic="wind")
        session.remember_search()
        self.assertEqual([2], [item.version for item in session.history])

    def test_only_the_latest_filters_for_an_earlier_topic_are_offered(self):
        session = Session(0)
        for state in (
            SearchState(topic="rain"),
            SearchState(topic="rain", formats={"include": ["CSV"]}),
            SearchState(topic="wind"),
        ):
            session.advance_turn()
            session.state = state
            session.remember_search()
        self.assertEqual([2], [s.version for s in session.earlier_searches()])

    def test_a_message_can_return_to_each_other_saved_search(self):
        """The filters tell two searches for the topic on the page apart."""
        first = SearchState(topic="rain")
        csv = SearchState(topic="rain", formats={"include": ["CSV"]})
        wind = SearchState(topic="wind")
        session = Session(0)
        for state in (first, wind, csv, first, csv):
            session.advance_turn()
            session.state = state
            session.remember_search()
        turn = session.previous_turn()
        self.assertEqual([first, wind], turn["earlier_searches"])
        self.assertEqual(["wind"], turn["earlier_topics"])
        sent = TurnRequest(query="Go back", state=session.state, **turn)
        self.assertEqual([first, wind], sent.earlier_searches)

    def test_a_search_that_was_listed_and_counted_is_sent_once(self):
        wind = SearchState(topic="wind")
        count = CountSelection(
            scope=wind,
            forms=["wind"],
            reference=False,
            quoted=[],
            basis="“wind”",
            lang=1,
        )
        session = Session(0)
        for state, selection in ((wind, None), (wind, count)):
            session.advance_turn()
            session.state = state
            session.remember_search(selection)
        self.assertEqual(2, len(session.history))
        session.state = SearchState(topic="rain")
        self.assertEqual([wind], session.previous_turn()["earlier_searches"])

    def test_long_topics_with_the_same_prefix_stay_distinct(self):
        from depositarai.api.conversation.turn.reply import read_list

        session = Session(1)
        prefix = "water " * 22
        for topic in (prefix + "Taipei", prefix + "Tainan", "rain"):
            session.advance_turn()
            session.state = SearchState(topic=topic)
            session.remember_search()
        topics = session.previous_turn()["earlier_topics"]
        reply = json.dumps({"list": topics[1], "words": "Taipei"})
        number = read_list(reply, "Taipei", "rain", topics)
        self.assertEqual(1, session.earlier_searches()[number - 1].version)
        self.assertIn("Taipei", topics[1])

    def test_tied_labels_cannot_replace_another_topic_or_the_page(self):
        prefix = "水" * 128
        suffix = "河" * 64
        unique = "rain" * 40
        session = Session(1)
        for topic in (unique, prefix + "甲" + suffix, prefix + "乙" + suffix):
            session.advance_turn()
            session.state = SearchState(topic=topic)
            session.remember_search()
        for page in (prefix, "水" * 61 + "..." + suffix):
            session.state = SearchState(topic=page)
            labels = session.previous_turn()["earlier_topics"]
            self.assertEqual(3, len(set(labels)))
            self.assertNotIn(page, labels)
            self.assertEqual(unique[:128], labels[-1])
            self.assertTrue(all(len(label) <= 128 for label in labels))

        session.advance_turn()
        session.state = SearchState(topic="all datasets")
        session.remember_search()
        session.state = SearchState(browse=True)
        labels = session.previous_turn()["earlier_topics"]
        self.assertNotIn("all datasets", labels)

    def test_a_version_prefix_can_also_be_a_saved_label(self):
        session = Session(0)
        prefix = "水" * 128
        suffix = "河" * 64
        for topic in (prefix + "甲" + suffix, prefix + "乙" + suffix):
            session.advance_turn()
            session.state = SearchState(topic=topic)
            session.remember_search()
        session.state = SearchState(topic=("1. " + prefix)[:128])
        labels = session.previous_turn()["earlier_topics"]
        self.assertEqual(labels[1], (".1. " + prefix)[:128])
        session.advance_turn()
        session.remember_search()
        session.state = SearchState(topic=(".1. " + prefix)[:128])
        labels = session.previous_turn()["earlier_topics"]
        self.assertEqual(3, len(set(labels)))
        self.assertNotIn(session.state.topic, labels)

    def test_memory_and_redis_keep_their_own_owner_formats(self):
        session = Session(0, owner="guest:" + "a" * 64)
        session.state = SearchState(topic="water")
        session.version = 1
        session.remember_search()
        raw = _encode(session)
        with self.assertRaises(SessionError):
            decode_session(raw)
        session.owner = "b" * 64
        self.assertEqual(
            session, decode_session(_encode(session, shared=True))
        )

    def test_extension_count_stays_out_of_schema_five(self):
        session = Session(0, version=1)
        before = _encode(session, shared=True)
        session.extensions = 1
        after = _encode(session, shared=True)
        self.assertEqual(before, after)
        self.assertEqual(5, json.loads(after)["schema_version"])
        self.assertEqual(1, decode_session(after).version)

    def test_an_older_record_has_no_history(self):
        session = Session(1, version=3, state=SearchState(topic="水"))
        old = json.loads(_encode(session))
        self.assertNotIn("history", old)
        saved = decode_session(json.dumps(old).encode())
        self.assertEqual((), saved.history)
        with self.assertRaises(SessionError):
            saved.saved_search(1)

    def test_a_record_of_another_version_asks_for_a_new_search(self):
        record = json.loads(_encode(Session(0)))
        without_text = {**record}
        del without_text["retrieval_text"]
        for changed in (
            {**record, "schema_version": 2},
            {**record, "pending": None},
            without_text,
        ):
            with self.subTest(changed=changed):
                with self.assertRaises(SessionError) as caught:
                    decode_session(json.dumps(changed).encode())
                self.assertEqual(
                    (410, "session_expired"),
                    (caught.exception.status, caught.exception.code),
                )

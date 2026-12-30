"""Check date range edits on a displayed list and their file filters."""

from collections.abc import Sequence

from depositarai.api.conversation.wire.types import SearchState
from tests.support.dataset_fixtures import (
    REFUSAL_CALLS,
    ConversationFixture,
    formats,
)

from .fixtures import TurnFixture


class WebHTTPTests(TurnFixture):
    def test_shown_results_coverage_edit_recovers_scope_and_keeps_safety(self):
        backend = self.use_conversation_engine()
        query = "Set the coverage to October 2024 through 2017 instead"
        for verdict in ("search", "out_of_scope", "unsafe"):
            with self.subTest(verdict=verdict):
                backend.scope = {"decision": "search"}
                original = self.start_reference_session(backend, "CSV")
                backend.plan = {
                    "kind": "refine",
                    "topic": None,
                    "roles": {"October 2024 through 2017": "include"},
                }
                backend.calls.clear()
                backend.scope = {"decision": verdict}
                if verdict == "unsafe":
                    result = self.reference_turn(query, 1, "rejected")
                    self.assertEqual("unsafe", result.reason)
                    self.assertEqual(original, result.state)
                    self.assertEqual(
                        REFUSAL_CALLS, [op for op, *_ in backend.calls]
                    )
                else:
                    self.assert_shown_coverage_edit(
                        backend, query, original, []
                    )

    def test_shown_results_coverage_edit_applies_trailing_file_exclusion(self):
        backend = self.use_conversation_engine()
        original = self.start_reference_session(backend, "CSV")
        backend.plan = {
            "kind": "refine",
            "topic": None,
            "roles": {
                "October 2024 through 2017": "include",
                "PDF": "exclude",
            },
        }
        backend.calls.clear()
        self.assert_shown_coverage_edit(
            backend,
            "For these results, set October 2024 through 2017 and exclude PDF",
            original,
            ["PDF"],
        )

    def test_shown_range_edit_applies_suffix_without_replacing_search(self):
        backend = self.use_conversation_engine()
        for tail, includes, excludes in (
            ("keep .tsv", ["tsv"], []),
            ("exclude .pdf", [], ["pdf"]),
        ):
            with self.subTest(tail=tail):
                original = self.start_reference_session(backend, "CSV")
                backend.plan = {
                    "kind": "refine",
                    "topic": None,
                    "roles": {
                        "October 2024 through 2017": "include",
                        "2": "include" if includes else "exclude",
                    },
                }
                backend.calls.clear()
                reply = self.reference_turn(
                    f"Change the date range to October 2024 through 2017 "
                    f"and {tail}",
                    1,
                )
                self.assertEqual(original.topic, reply.state.topic)
                self.assertEqual(original.formats, reply.state.formats)
                expected = formats(includes, exclude=excludes)
                self.assertIsNotNone(reply.state.extensions)
                self.assertEqual(expected, reply.state.extensions.model_dump())
                self.assertEqual(
                    ["期間已改為 2017 年～2024 年 10 月。"], reply.notices
                )
                (payload,) = [
                    p for op, p, _ in backend.calls if op == "retrieve"
                ]
                self.assertEqual(original.topic, payload["query"])
                self.assertEqual(
                    {
                        "time": {"start": "2017-01-01", "end": "2024-10-31"},
                        "formats": original.formats.model_dump(),
                        "extensions": expected,
                    },
                    payload["conditions"],
                )

    def assert_shown_coverage_edit(
        self,
        backend: ConversationFixture,
        query: str,
        original: SearchState,
        excluded: Sequence[str],
    ):
        result = self.reference_turn(query, 1)
        self.assertTrue(self.upstream.calls[-1]["previous_dataset_ids"])
        self.assertEqual(original.topic, result.state.topic)
        expected_files = formats(["CSV"], exclude=["ZIP", *excluded])
        self.assertEqual(expected_files, result.state.formats.model_dump())
        applied = result.search.applied_conditions
        self.assertEqual(expected_files, applied.formats.model_dump())
        bounds = {"start": "2017-01-01", "end": "2024-10-31"}
        self.assertEqual(
            {"start": "2017", "end": "2024-10"}, result.state.time.model_dump()
        )
        self.assertEqual(bounds, applied.time.model_dump(include=set(bounds)))
        self.assertEqual(
            ["期間已改為 2017 年～2024 年 10 月。"], result.notices
        )
        (payload,) = [p for op, p, _ in backend.calls if op == "retrieve"]
        self.assertEqual(original.topic, payload["query"])
        self.assertEqual(bounds, payload["conditions"]["time"])
        self.assertEqual(expected_files, payload["conditions"]["formats"])

    def test_mixed_coverage_edit_applies_reversed_dates_and_suffixes(self):
        backend = self.use_conversation_engine()
        previous = self.start_reference_session(backend, "CSV")
        session = self.store.get(self.token)
        backend.scope = {"decision": "out_of_scope"}
        backend.plan = {
            "kind": "refine",
            "roles": {
                "2022年6月回溯至2016年": "include",
                ".tab": "include",
                ".svg": "exclude",
                ".dat": "topic",
            },
        }

        reply = self.reference_turn(
            "把期間改成2022年6月回溯至2016年，加入 .tab，略過 .svg；優先 .dat",
            1,
        )
        self.assertEqual(previous.topic, reply.state.topic)
        self.assertEqual(previous.formats, reply.state.formats)
        self.assertEqual("2016", reply.state.time.start)
        self.assertEqual("2022-06", reply.state.time.end)
        self.assertEqual(["tab"], reply.state.extensions.include)
        self.assertEqual(["svg"], reply.state.extensions.exclude)
        applied = reply.search.applied_conditions
        self.assertEqual(reply.state.formats, applied.formats)
        self.assertEqual(reply.state.extensions, applied.extensions)
        self.assertIn(".dat", "".join(reply.notices))
        self.assertEqual(reply.state, session.state)

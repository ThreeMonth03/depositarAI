"""Check how failed or late suggestions affect the search reply."""

from types import SimpleNamespace
from unittest.mock import patch

from depositarai.api.retrieval import retrieval_backend
from depositarai.api.shared.backend_contract import (
    BackendFailure,
    CallDeadline,
)
from tests.api.retrieval.fixtures.choices import IndexServer, SuggestionCase
from tests.support.dataset_fixtures import formats
from tests.support.sealed_catalog_fixture import _record


class FilterSuggestionTests(SuggestionCase):
    def test_partial_or_wrong_examples_do_not_discard_counts(self):
        self.publish({"one": {"title": "Water"}})
        state = {"topic": "water", "formats": formats(["PDF"])}
        original = IndexServer._search
        attempted = []

        def broken(client, body):
            response = original(client, body)
            if "should" in body["query"]["bool"]:
                attempted.append(defect)
                if defect == "timeout":
                    raise TimeoutError
                if defect == "partial":
                    response["timed_out"] = True
                else:
                    response["hits"]["hits"][0]["_source"]["url"] = "bad"
            return response

        for defect in ("partial", "wrong", "timeout"):
            with (
                self.subTest(defect=defect),
                patch.object(IndexServer, "_search", broken),
            ):
                search = self.search(state)
                self.assertEqual([], search["cards"])
                self.assertEqual(
                    [{"group": "formats_include", "count": 1}],
                    search["filter_suggestions"],
                )

        self.assertEqual(["partial", "wrong", "timeout"], attempted)

    def test_suggestions_leave_time_for_the_reply_after_retrieval(self):
        self.publish({"one": {"title": "Typhoons"}})
        state = {"topic": "typhoons", "publisher": formats(["研究室"])}
        clock = [0.0]
        call = self.backend.call

        async def spend(operation, payload, timeout):
            result = await call(operation, payload, timeout)
            if operation == "retrieve":
                clock[0] += 23.75
            return result

        with (
            patch.object(self.backend, "call", spend),
            patch("time.monotonic", lambda: clock[0]),
            patch("depositarai.api.conversation.context.TURN_DEADLINE_S", 25),
        ):
            search = self.search(state)
        self.assertEqual(1, len(search["cards"]))
        limits = {op: seconds for op, _, seconds in self.backend.calls}
        self.assertEqual(0.25, limits["filter_suggestions"])

    def test_an_optional_failure_keeps_the_search(self):
        self.publish({"one": {"title": "Typhoons"}})
        state = {"topic": "typhoons", "publisher": formats(["研究室"])}
        call = self.backend.call

        async def unavailable(operation, payload, timeout):
            if operation == "filter_suggestions":
                raise BackendFailure("optional lookup unavailable")
            return await call(operation, payload, timeout)

        with patch.object(self.backend, "call", unavailable):
            search = self.search(state)
        self.assertEqual(1, len(search["cards"]))
        self.assertNotIn("filter_suggestions", search)

    def test_example_lookup_reserves_half_the_remaining_budget(self):
        self.publish({"one": {"title": "Water"}})
        with (
            patch.object(CallDeadline, "remaining", return_value=8),
            patch.object(retrieval_backend, "CallDeadline") as child,
        ):
            child.return_value.run.return_value = []
            search = CallDeadline(10).run(
                self.search, {"topic": "water", "formats": formats(["PDF"])}
            )
        child.assert_called_once_with(4)
        (offer,) = search["filter_suggestions"]
        self.assertEqual(1, offer["count"])
        self.assertNotIn("example", offer)

    def test_withdrawals_before_and_during_lookup(self):
        self.publish(
            {
                name: {"title": f"水質 {name}", "resources": []}
                for name in "abc"
            }
        )
        state = {"topic": "水質", "file_access": formats(["available"])}
        first, second = (_record(n, "a")["id"] for n in (1, 2))
        ids = {first}
        call = self.backend.call

        observed = []

        async def withdraw(operation, payload, timeout):
            reply = await call(operation, payload, timeout)
            if operation == "filter_suggestions":
                observed.append(
                    (payload["withdrawn"], reply["suggestions"][0]["count"])
                )
                ids.add(second)
            return reply

        with (
            patch.object(self.backend, "call", withdraw),
            patch(
                "depositarai.api.conversation.execute.search.withdrawals",
                return_value=SimpleNamespace(ids=ids),
            ),
        ):
            search = self.search(state)
        self.assertNotIn("filter_suggestions", search)
        self.assertEqual({first, second}, ids)
        self.assertEqual([([first], 2)], observed)
        self.assertEqual(
            [_record(n, "a")["id"] for n in (2, 3)],
            self.requests[-1]["query"]["bool"]["filter"][-1]["ids"]["values"],
        )

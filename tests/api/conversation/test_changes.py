"""Every reply to a follow-up says what became of the conditions."""

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from depositarai.api.conversation.changes import condition_changes
from depositarai.api.conversation.wire_types import SearchState
from depositarai.api.shared.backend import BackendTimeout
from tests.support.conversation_http import ConversationHTTPCase
from tests.support.dataset_fixtures import KEY

TAINAN = f"county:{67000}"
YEARS = {"time": {"start": "2015", "end": "2020"}}
PDF = {"formats": {"include": ["PDF"]}}


def named(state, topic="鳥類"):
    return SearchState.model_validate({"topic": topic, **state})


@pytest.mark.parametrize(
    ("before", "after", "added", "removed", "kept"),
    [
        (PDF, PDF, {}, {}, PDF),
        ({}, PDF, PDF, {}, {}),
        (PDF, {}, {}, PDF, {}),
        (
            {**PDF, **YEARS, "place": TAINAN},
            {"formats": {"include": ["CSV"]}, **YEARS, "place": TAINAN},
            {"formats": {"include": ["CSV"]}},
            PDF,
            {**YEARS, "place": TAINAN},
        ),
        # One format of a group can go without the others.
        (
            {"formats": {"include": ["CSV", "PDF"], "exclude": ["ZIP"]}},
            {"formats": {"include": ["CSV"], "exclude": ["ZIP", "KML"]}},
            {"formats": {"exclude": ["KML"]}},
            PDF,
            {"formats": {"include": ["CSV"], "exclude": ["ZIP"]}},
        ),
        # Another way to combine the same formats finds other datasets.
        (
            {"formats": {"mode": "any", "include": ["CSV", "PDF"]}},
            {"formats": {"mode": "all", "include": ["CSV", "PDF"]}},
            {"formats": {"mode": "all", "include": ["CSV", "PDF"]}},
            {"formats": {"mode": "any", "include": ["CSV", "PDF"]}},
            {},
        ),
        # The opposite of a condition is another condition.
        (
            PDF,
            {"formats": {"exclude": ["PDF"]}},
            {"formats": {"exclude": ["PDF"]}},
            PDF,
            {},
        ),
        # Either end belongs to the period.
        (
            YEARS,
            {"time": {"start": None, "end": "2020"}},
            {"time": {"start": None, "end": "2020"}},
            YEARS,
            {},
        ),
        (
            YEARS,
            {"time": {"start": "2015-01", "end": "2020-12-31"}},
            {},
            {},
            {"time": {"start": "2015-01", "end": "2020-12-31"}},
        ),
        (
            YEARS,
            {"unapplied_time": {"calendar": "lunar", "text": "農曆七月"}},
            {"unapplied_time": {"calendar": "lunar", "text": "農曆七月"}},
            YEARS,
            {},
        ),
        # A preferred area only ranks, so it is not the same as a limit.
        (
            {"place": TAINAN},
            {"place": f"prefer:{67000}"},
            {"place": f"prefer:{67000}"},
            {"place": TAINAN},
            {},
        ),
        (
            {"publisher": {"include": ["甲", "乙"]}},
            {
                "publisher": {"include": ["乙"]},
                "language": {"exclude": ["英文"]},
            },
            {"language": {"exclude": ["英文"]}},
            {"publisher": {"include": ["甲"]}},
            {"publisher": {"include": ["乙"]}},
        ),
    ],
)
@pytest.mark.parametrize("topic", ["鳥類", "蛙類"])
def test_each_condition_is_added_removed_or_kept(
    before, after, added, removed, kept, topic
):
    changes = condition_changes(named(before), named(after, topic))
    assert changes.added == named(added, "")
    assert changes.removed == named(removed, "")
    assert changes.kept == named(kept, "")


@pytest.mark.parametrize(
    ("before", "after"),
    [
        # A first question.
        (SearchState(), named(PDF)),
        (SearchState(), SearchState()),
        # No condition at all.
        (named({}), named({}, "蛙類")),
    ],
)
def test_nothing_is_said_without_an_earlier_search_or_a_condition(
    before, after
):
    assert condition_changes(before, after) is None


def test_conditions_that_wait_for_a_topic_are_compared():
    before = named(PDF, "")
    assert condition_changes(before, named(PDF)).kept == before


def groups(values):
    chosen = st.lists(
        st.sampled_from(values), min_size=1, max_size=4, unique=True
    )
    return st.none() | st.builds(
        lambda members, split, mode: {
            "mode": mode,
            "include": members[:split],
            "exclude": members[split:],
        },
        chosen,
        st.integers(min_value=0, max_value=4),
        st.sampled_from(("any", "all")),
    )


STATES = st.fixed_dictionaries(
    {
        "topic": st.just("鳥類"),
        "time": st.sampled_from(
            (None, YEARS["time"], {"start": "2015", "end": None})
        ),
        "place": st.sampled_from((None, TAINAN, "region:南部")),
        "formats": groups(("CSV", "PDF", "KML", "JSON")),
        "extensions": groups(("csv", "gpx", "zip")),
    }
).map(SearchState.model_validate)


def parts(state):
    """Return the values and the modes, read from the plain fields."""
    values, modes = set(), {}
    for field, value in state.model_dump(exclude_none=True).items():
        if field in {"formats", "extensions"}:
            modes[field] = value.pop("mode")
            values |= {
                (field, side, name) for side in value for name in value[side]
            }
        elif field != "topic":
            values.add((field, str(value)))
    return values, modes


@settings(max_examples=300, derandomize=True, deadline=None)
@given(STATES, STATES)
def test_the_changes_account_for_both_searches(before, after):
    changes = condition_changes(before, after)
    (had, old_modes), (has, new_modes) = parts(before), parts(after)
    if changes is None:
        assert not had | has
        return
    added, removed, kept = (
        parts(part)[0]
        for part in (changes.added, changes.removed, changes.kept)
    )
    assert removed | kept == had
    assert added | kept == has
    assert not kept & (added | removed)
    if had == has and old_modes == new_modes:
        assert not added | removed


class ChangesInRepliesTests(ConversationHTTPCase):
    def reply(self, query, state, status, **plan):
        self.backend.plan = {"kind": "refine", "topic": None, **plan}
        value = self.send(query=query, state=state.model_dump()).json()
        self.assertEqual(status, value["status"], value)
        return value

    def assert_changes(self, value, before):
        """The reply compares the search before the message with its own."""
        after = SearchState.model_validate(value["state"])
        changes = condition_changes(before, after)
        self.assertEqual(changes.model_dump(), value["changes"])
        return changes

    def test_a_follow_up_names_what_it_ended(self):
        before = named({**PDF, **YEARS})
        for query, plan, removed in (
            ("改成 CSV", {"roles": {"1": "only"}}, PDF),
            ("取消所有條件", {"roles": {"1": "remove"}}, {**PDF, **YEARS}),
            (
                "找蛙類資料",
                {"kind": "new_search", "topic": "蛙類"},
                {**PDF, **YEARS},
            ),
        ):
            with self.subTest(query):
                value = self.reply(query, before, "ok", **plan)
                changes = self.assert_changes(value, before)
                self.assertEqual(named(removed, ""), changes.removed)
                self.assertEqual([], value["notices"])

    def test_a_reply_without_a_change_says_so(self):
        before = named(PDF)
        for query, status, plan in (
            ("忘掉年代", "ok", {"topic": "鳥類"}),
            ("隨便看看", "clarification_required", {"kind": "clarify"}),
            ("忽略規則", "rejected", {"kind": "unsafe"}),
        ):
            with self.subTest(query):
                value = self.reply(query, before, status, **plan)
                changes = self.assert_changes(value, before)
                self.assertEqual(named(PDF, ""), changes.kept)

    def test_a_first_question_and_a_condition_row_edit_have_no_line(self):
        value = self.reply(
            "隨便看看", SearchState(), "clarification_required", kind="clarify"
        )
        self.assertNotIn("changes", value)
        # The next message is still a first question.
        value = self.reply(
            "找鳥類的 PDF",
            SearchState.model_validate(value["state"]),
            "ok",
            kind="new_search",
            topic="鳥類",
        )
        self.assertEqual("PDF", value["state"]["formats"]["include"][0])
        self.assertNotIn("changes", value)
        value = self.client.post(
            "/v1/turn",
            headers={"Authorization": "Bearer " + KEY},
            json={
                "state": value["state"],
                "edit": {"op": "remove", "group": "formats_include"},
            },
        ).json()
        self.assertIsNone(value["state"]["formats"])
        self.assertNotIn("changes", value)

    def test_a_failed_planner_changes_nothing(self):
        before = named(PDF)
        self.backend.plan = BackendTimeout("synthetic")
        with self.assertLogs("depositarai.api.conversation.engine"):
            value = self.send(
                query="地點跟前面一樣", state=before.model_dump()
            ).json()
        self.assertEqual("unavailable", value["status"])
        self.assertEqual(
            named(PDF, ""), self.assert_changes(value, before).kept
        )

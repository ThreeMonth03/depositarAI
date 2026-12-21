"""Replay the reviewed snapshot and check notices against committed state."""

import json
import re
from itertools import chain

import pytest

from search.api.conversation.places import area_label
from search.operations.shared.paths import repository_root
from search.planning.predicates import MAX_DAY, MIN_DAY, date_bounds
from tests.api.conversation import test_conversation_model_replies
from tests.support import compare_conversation, conversation_regressions
from tests.support.conversation_http import ConversationHTTPCase
from tests.support.dataset_fixtures import formats

pytestmark = pytest.mark.image

_FIXTURES = repository_root() / "tests/support"
_FACETS = ("topic", "time", "formats", "extensions", "place", "unapplied_time")
# The historical comparison corpus keeps private narratives outside the repo.
# The replay table includes every checked-in synthetic comparison case and
# the browser turns needed to reconstruct the original sessions.
_HISTORICAL = json.loads(
    (_FIXTURES / "conversation_notice_snapshot.json").read_text(
        encoding="utf-8"
    )
)
_CAPTURED = json.loads(
    (_FIXTURES / "conversation_model_replies.json").read_text(encoding="utf-8")
)

# Annotated from the wording alone. Titles, withdrawals, negative operands
# and options awaiting clarification do not assert a positive condition.
_NAMED_CUES = json.loads(
    (_FIXTURES / "conversation_notice_cues.json").read_text(encoding="utf-8")
)


_CAPTURED_NOTICE_KEYS = {
    "descending-browse-en": ["range_corrected:2014:2022"],
    "descending-browse-zh": ["range_corrected:2016:2021"],
    "coverage-format-browse-zh": [
        "calendar_converted:2017",
        "calendar_converted:2021",
    ],
}
_CLEAR_EXTENSIONS = {
    "clear-4": formats(["tsv"]),
    "clear-6": formats(exclude=["txt"]),
}
_SYNTHETIC_NOTICE_KEYS = {
    "clear-1": ["conditions_omitted:PDF"],
    "clear-2": ["conditions_omitted:CSV"],
    "clear-3": ["conditions_omitted:JSON"],
    "clear-5": ["conditions_omitted:.txt"],
    "cross-1": ["conditions_omitted:2021 年、一年"],
    "cross-2": ["conditions_omitted:2021 年、一年"],
    "cross-3": ["conditions_omitted:2021 年、一年"],
    "cross-4": ["conditions_omitted:一年、2021 年"],
}


def _grammar_cases():
    yield from conversation_regressions.grammar_regressions()
    for index, case in enumerate(
        conversation_regressions.written_format_regressions(), 1
    ):
        yield (f"written-{index}", *case)
    for index, case in enumerate(
        conversation_regressions.cross_clause_period_regressions(), 1
    ):
        yield (f"cross-{index}", *case)


def _summarize(response, reply, backend):
    summary = compare_conversation._result(response, reply, backend)
    summary["notice_details"] = reply.get("notice_details")
    summary["notices"] = reply.get("notices", ())
    summary["notice_keys"] = _notice_keys(reply)
    return summary


def _notice_keys(reply):
    return sorted(
        key
        for item in (reply.get("notice_details") or {}).get("notices", ())
        for key in _item_keys(item)
    )


def _item_keys(item):
    code = item.get("code")
    if code is None:
        return
    params = item.get("params", {})
    if code == "range_corrected":
        yield f"{code}:{params['start']}:{params['end']}"
    elif code == "calendar_converted":
        yield f"{code}:{params['date']}"
    elif labels := params.get("labels"):
        yield from (f"{code}:{label['value']}" for label in labels)
    elif value := params.get("value"):
        yield f"{code}:{value}"
    else:
        yield code


@pytest.fixture(scope="module")
def historical_replies():
    expected = compare_conversation._expectations()
    fixture_ids = {row["id"] for row in _HISTORICAL}
    assert {
        key for key in expected if key.startswith("synthetic-")
    } <= fixture_ids
    return compare_conversation._replay(_HISTORICAL, _summarize)


@pytest.mark.parametrize("case", _HISTORICAL, ids=lambda row: row["id"])
def test_historical_notice_snapshot(case, historical_replies):
    expected = case["expected"]
    reply = historical_replies[case["id"]]
    assert reply["status"] == expected["status"], case["request"]
    _assert_facets(reply, expected["facets"])
    assert reply["notice_keys"] == sorted(expected["notice_keys"])


def _replay_captured(case):
    test = test_conversation_model_replies.CapturedPlanHTTPTests()
    test.setUp()
    try:
        return test._replay(case)
    finally:
        test.doCleanups()


@pytest.fixture(scope="module")
def captured_replies():
    return {name: _replay_captured(case) for name, case in _CAPTURED.items()}


@pytest.mark.parametrize("name", _CAPTURED)
def test_captured_notice_snapshot(name, captured_replies):
    case = _CAPTURED[name]
    reply = captured_replies[name]
    expected = case["expected"]
    years = expected["time"]
    _assert_facets(
        reply,
        {
            "time": dict(zip(("start", "end"), map(str, years)))
            if years
            else None,
            "formats": expected["formats"],
            "extensions": expected["extensions"],
        },
        fields=_FACETS[1:],
    )
    assert _notice_keys(reply) == _CAPTURED_NOTICE_KEYS.get(name, [])


_GRAMMAR = {
    name: (request, plan, facets)
    for name, request, plan, facets in _grammar_cases()
}


def _replay_synthetic(request, plan):
    case = ConversationHTTPCase()
    case.setUp()
    try:
        case.backend.plan = plan
        response = case.send(**request)
    finally:
        case.doCleanups()
    assert response.status_code == 200
    reply = response.json()
    assert reply["status"] == "ok"
    return reply


@pytest.fixture(scope="module")
def synthetic_replies():
    return {
        name: _replay_synthetic(request, plan)
        for name, (request, plan, _) in _GRAMMAR.items()
    }


@pytest.mark.parametrize("name", _GRAMMAR)
def test_synthetic_notice_snapshot(name, synthetic_replies):
    request, plan, facets = _GRAMMAR[name]
    reply = synthetic_replies[name]
    prior = request.get("state", {})
    expected = {"topic": plan["topic"] or prior.get("topic"), **(facets or {})}
    if name.startswith("clear-"):
        expected["extensions"] = _CLEAR_EXTENSIONS.get(name)
    if name.startswith("cross-") and facets is None:
        expected["time"] = prior["time"]
    _assert_facets(reply, expected)
    assert _notice_keys(reply) == _SYNTHETIC_NOTICE_KEYS.get(name, [])


def _assert_facets(reply, expected, *, fields=_FACETS):
    state = reply["state"] or {}
    assert {key: state.get(key) for key in fields} == {
        key: expected.get(key) for key in fields
    }


def test_notices_agree_with_committed_state(
    historical_replies, captured_replies, synthetic_replies, subtests
):
    historical = (
        (case["id"], case["request"]["query"], historical_replies[case["id"]])
        for case in _HISTORICAL
    )
    captured = (
        (name, case["query"], captured_replies[name])
        for name, case in _CAPTURED.items()
    )
    synthetic = (
        (name, request["query"], synthetic_replies[name])
        for name, (request, _, _) in _GRAMMAR.items()
    )
    for name, query, reply in chain(historical, captured, synthetic):
        with subtests.test(case=name):
            _assert_notice_properties(reply, _NAMED_CUES[query])


def _assert_notice_properties(reply, cues):
    # Browser cases expose the state saved by the session as well as the reply.
    state = (reply.get("committed") or reply["state"]) or {}
    items = (reply.get("notice_details") or {}).get("notices", ())
    for item in items:
        _assert_applied_claim(item, state)
    omissions = {
        label["value"]
        for item in items
        if item.get("code") == "conditions_omitted"
        for label in item["params"]["labels"]
    }
    if not items:
        # The browser operator route returns the legacy notice text.
        prefix = "未套用的條件："
        omissions.update(
            label
            for notice in reply.get("notices", ())
            if notice.startswith(prefix)
            for label in notice.removeprefix(prefix)
            .split("。", 1)[0]
            .split("、")
        )
    for cue in cues:
        facet, value = cue.split(" ", 1)
        assert _cue_is_applied(state, facet, value) or _mentions_cue(
            omissions, facet, value
        ), (cue, state, omissions)


def _assert_applied_claim(item, state):
    code, params = item.get("code"), item.get("params", {})
    if code == "applied_area":
        assert state.get("place")
        assert params["value"] == area_label(state["place"])
    elif code == "range_corrected":
        assert state.get("time")
        assert _period_bounds(params) == _period_bounds(state["time"])
    elif code == "calendar_converted":
        assert _cue_is_applied(state, "date", params["date"])


def _period_bounds(period):
    start, end = period.get("start"), period.get("end")
    return (
        date_bounds(start)[0] if start else MIN_DAY,
        date_bounds(end)[1] if end else MAX_DAY,
    )


def _cue_is_applied(state, facet, value):
    if facet in {"format", "suffix"}:
        field = "formats" if facet == "format" else "extensions"
        return value in (state.get(field) or {}).get("include", ())
    if facet == "area":
        place = state.get("place")
        return bool(place and area_label(place) == value)
    period = state.get("time")
    if not period:
        return False
    lower, upper = _period_bounds(period)
    first, last = date_bounds(value)[:2]
    if facet == "date":
        return lower <= first <= last <= upper
    endpoint = {"start": lower == first, "end": upper == last}
    return endpoint[facet]


def _mentions_cue(omissions, facet, value):
    if facet in {"format", "suffix"}:
        token = value if facet == "format" else "." + value
        pattern = rf"(?<![\w.]){re.escape(token)}(?![\w])"
        return token in omissions or any(
            label.startswith("「") and re.search(pattern, label)
            for label in omissions
        )
    prefixes = {
        "area": ("region",),
        "date": ("period",),
        "start": ("period_after", "set_coverage_start"),
        "end": ("period_before", "set_coverage_end"),
    }
    return value in omissions or any(
        f"{prefix} {value}" in omissions for prefix in prefixes[facet]
    )

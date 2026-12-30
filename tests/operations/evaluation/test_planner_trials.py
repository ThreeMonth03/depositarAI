"""Exercise the bilingual planner trials without a service."""

import json
from datetime import date

import pytest

from depositarai.api.conversation.planning import PlannerRetry
from depositarai.api.conversation.turn import ask
from depositarai.api.conversation.wire.types import SearchState
from depositarai.ollama import OPTIONS
from depositarai.operations.evaluation import model_swap, planner_trials
from depositarai.operations.evaluation.planner_cases import (
    Expected,
    Trial,
    groups,
)
from depositarai.operations.evaluation.turn_roles import RecordedTurn, replay
from tests.support.dataset_fixtures import with_usual

ROLES = ("include",) * 6 + ("remove", "remove", "exclude", "only", "only")


def answers():
    """Give the model's words and roles, before the program acts on them."""
    yield from _group(
        "冬天",
        "冬天",
        "幼鳥",
        "幼鳥",
        "蝴蝶",
        "青蛙",
        "潮汐",
        "渡輪",
        "果園",
        "橋梁",
    )
    yield from _counts(
        ("稻作", "公園", "候鳥"),
        ("from", "include", None),
        ("山區", "車流量統計", "降雨天數統計"),
        "include",
        "水質的",
        ("from", "include"),
        "topic",
    )
    yield from _group(
        "winter",
        "winter",
        "Juveniles",
        "Young",
        "butterflies",
        "frogs",
        "tides",
        "ferries",
        "orchard",
        "bridge",
    )
    yield from _counts(
        ("coastal erosion", "bird migration", "kelp"),
        ("from", "include", "include"),
        ("people live", "bicycle counts", "accident counts"),
        "from",
        "water quality",
        ("include", "from"),
        None,
    )


def _group(*words):
    season, again, young, other_young, switched, restarted = words[:6]
    for topic in (season, again, None, young, other_young, None):
        yield {"kind": "refine", "topic": topic, "roles": {"1": "include"}}
    for role in ROLES:
        yield {"kind": "refine", "roles": {"1": role}}
    yield {"kind": "refine"}
    for kind in ("replace", "replace", "new_search"):
        yield {"kind": kind, "topic": switched}
    for kind in ("new_search", "new_search", "replace"):
        yield {"kind": kind, "topic": restarted}
    for rank in (1, 2):
        for chosen in (None, rank, None):
            yield {"kind": "record_question", "record": chosen}
    yield from _subject_changes(*words[6:])


def _subject_changes(tides, ferries, orchard, bridge):
    for topic in (tides, ferries):
        for kind in ("replace", "replace", "new_search"):
            yield {"kind": kind, "topic": topic}
    for topic in (orchard, bridge):
        for _ in range(3):
            yield {
                "kind": "new_search",
                "topic": topic,
                "roles": {"1": "include", "2": "include"},
            }


def _counts(topics, roles, searches, period, water, conditions, file_role):
    for topic, role in zip(topics, roles, strict=True):
        yield {
            "kind": "count",
            "topic": topic,
            "roles": {"1": role} if role else {},
        }
    for role in ("include", "also" if file_role else "include", "include"):
        yield {"kind": "count", "roles": {"1": role}}
    for topic, role in zip(
        searches, ("include", period, "include"), strict=True
    ):
        yield {"kind": "new_search", "topic": topic, "roles": {"1": role}}
    yield {
        "kind": "count",
        "topic": water,
        "roles": dict(zip(("1", "2"), conditions, strict=True)),
    }
    yield {"kind": "record_question"}
    yield {
        "kind": "record_question",
        "roles": {"1": file_role} if file_role else {},
    }


class Planner:
    def __init__(self, replies):
        self.replies = iter(replies)
        self.requests = []

    def generate(self, prompt, query, schema, **options):
        self.requests.append(json.loads(query))
        reply = next(self.replies)
        if isinstance(reply, BaseException):
            raise reply
        return {
            "status": "incomplete" if reply is None else "ok",
            "visible_output": model_reply(reply or {}, schema),
            "model_http_ms": 3,
        }


def report(capsys):
    return [json.loads(line) for line in capsys.readouterr().out.splitlines()]


def test_all_groups_and_resume(tmp_path, capsys, monkeypatch):
    suite = groups()
    assert [len(cases) for cases in suite.values()] == [18, 18]
    path = tmp_path / "run.jsonl"
    replies = list(answers())
    first = Planner([*replies[:7], KeyboardInterrupt()])
    with pytest.raises(KeyboardInterrupt):
        planner_trials.main([str(path)], first)
    with path.open("ab") as stream:
        stream.write(b'{"run":')
    rest = Planner(replies[7:])
    planner_trials.main([str(path)], rest)
    rows = report(capsys)
    assert len(rest.requests) == 101
    assert len(rows) == 39
    assert rows[-1]["groups_passed"] == 36, rows
    assert rows[-1]["correct"] == 108
    assert all(
        t.turn.supports_place
        for cases in suite.values()
        for group in cases
        for t in group.trials
    )
    assert rows[-1]["justified_doubts"] == 4
    assert rows[-1]["calls"] == 108
    assert rows[-1]["median_ms"] == rows[-1]["p95_ms"] == 3
    assert rows[-1]["correct_within_8s"] == 108
    assert len(path.read_text().splitlines()) == 108
    for line in path.read_text().splitlines():
        assert date.fromisoformat(json.loads(line)["capture_date"])
    planner_trials.main([str(path)], Planner([]))
    assert report(capsys) == rows
    with pytest.raises(SystemExit, match="Use a new file"):
        planner_trials.main([str(path), "--format-hints"], Planner([]))
    for sent, key in (
        (OPTIONS, "seed"),
        (ask.SECOND_TRY, "no_topic"),
        (vars(ask), "ENDS_LIMIT"),
        (ask.FIELD_MEANINGS, "time"),
        (vars(ask), "PROMPT"),
    ):
        with monkeypatch.context() as changed:
            changed.setitem(sent, key, "other")
            with pytest.raises(SystemExit, match="Use a new file"):
                planner_trials.main([str(path)], Planner([]))


def test_bad_planner_loses_winter_and_guesses_a_record(tmp_path, capsys):
    replies = list(answers())
    replies[0] = replies[2]
    replies.insert(1, TimeoutError())
    replies[13] = {"kind": "refine", "roles": {"1": "unsure"}}
    replies[30] = replies[29]
    planner_trials.main([str(tmp_path / "run")], Planner(replies))
    rows = report(capsys)
    # A missing subject word fails the topic check. No condition was lost.
    assert rows[0]["request"]["failures"] == ["topic"]
    assert "timeout" in rows[0]["paraphrase"]["failures"]
    assert rows[0]["change"]["failures"] == []
    assert rows[4]["request"]["failures"] == ["filters", "notices"]
    assert rows[9]["change"]["failures"] == ["record"]
    assert rows[-1]["groups_passed"] == 33


@pytest.mark.parametrize(
    ("replies", "usable"),
    [
        ([ValueError("model HTTP failure")], False),
        ([None, None], False),
        ([{}, {}], False),
        ([None, {"kind": "refine", "roles": {"1": "include"}}], True),
    ],
)
def test_a_trial_needs_a_usable_reply_of_the_planner(replies, usable):
    """The program can make this edit without the planner."""
    trial = groups()["zh-TW"][2].trials[0]
    row = replay(Planner(replies), trial.turn, production=True)
    failures = planner_trials.score(row, trial.expected).failures
    assert ("failed" in failures) is not usable
    assert usable is (not failures)


def test_a_count_with_a_missing_filter_fails_even_if_the_page_stays():
    trial = groups()["en"][15].trials[2]
    row = replay(
        Planner([{"kind": "count", "roles": {"1": "include"}}]),
        trial.turn,
        production=True,
    )
    assert planner_trials.score(row, trial.expected).failures == []
    row["count_scope"]["formats"] = None
    assert planner_trials.score(row, trial.expected).failures == [
        "count_scope"
    ]


def test_retry_and_rank_use_production_decisions():
    first = groups()["en"][0].trials[0]
    model = Planner([{"kind": "broken"}, list(answers())[54]])
    row = replay(model, first.turn, production=True)
    assert [call["second_try"] for call in row["calls"]] == [None, "unusable"]
    score = planner_trials.score(row, first.expected)
    assert (score.failures, score.unreadable) == ([], 1)
    recording = planner_trials.Recording(
        model_swap.Start.model_construct(request_count=0)
    )
    recording.record(0, first, row, "2026-01-01", score)
    [case] = recording.cases
    assert not case.failed
    assert case.unreadable
    assert (case.refused, case.correct) == (False, True)
    rank = groups()["en"][9].trials[0]
    model = Planner([{"kind": "record_question"}])
    row = replay(model, rank.turn, production=True)
    assert row["record"] == 2


def test_the_recording_says_that_the_planner_refused():
    wanted = Expected(SearchState(topic="owls"), kind="new_search")
    trial = Trial(RecordedTurn(query="owls"), wanted)
    row = replay(Planner([{"kind": "unsafe"}]), trial.turn, production=True)
    recording = planner_trials.Recording(
        model_swap.Start.model_construct(request_count=0)
    )
    score = planner_trials.score(row, wanted)
    recording.record(0, trial, row, "2026-01-01", score)
    [case] = recording.cases
    assert not case.failed
    assert (case.refused, case.correct) == (True, False)


def test_only_a_reply_that_nobody_can_read_counts_as_unreadable():
    wanted = SearchState(topic="owls", formats={"include": ["CSV"]})
    trial = Trial(
        RecordedTurn(query="CSV about owls"),
        Expected(wanted, kind="new_search"),
    )
    usable = {"kind": "new_search", "topic": "owls", "roles": {"1": "include"}}
    model = Planner([{**usable, "topic": None}, usable])
    row = replay(model, trial.turn, production=True)
    assert [call["retry_reason"] for call in row["calls"]] == [
        None,
        PlannerRetry.NO_TOPIC,
    ]
    assert planner_trials.score(row, trial.expected).unreadable == 0
    row = replay(Planner([usable]), trial.turn, production=True)
    assert planner_trials.score(row, trial.expected).unreadable == 0


def test_only_the_variant_shows_applied_effects():
    state = SearchState(topic="birds", formats={"include": ["CSV"]})
    turn = RecordedTurn(query="PDF", state=state)
    reply = {"kind": "refine", "roles": {"1": "also"}}
    model = Planner([reply, reply])
    for hints in (False, True):
        row = replay(model, turn, production=True, hints=hints)
        assert row["places_reread"] is True
    first, second = [r["conditions"]["1"] for r in model.requests]
    assert "effects" not in first
    assert second["effects"]["also"] == "CSV or PDF"
    assert second["effects"]["only"] == "PDF"
    assert state.formats.include == ["CSV"]


def test_formats_are_sets_but_extra_limits_fail():
    state = SearchState(topic="birds", formats={"include": ["CSV", "PDF"]})
    row = {
        "kind": "refine",
        "record": None,
        "notices": [],
        "latest_first": False,
        "calls": [{"model_ms": 9000, "status": "ok"}],
        "state": state.updated(
            {"formats": {"include": ["PDF", "CSV"]}}
        ).model_dump(),
    }
    assert planner_trials.score(row, Expected(state)).failures == []
    row["state"]["topic"] = "BIRDS"
    assert planner_trials.score(row, Expected(state)).failures == []
    assert planner_trials.score(
        {**row, "latest_first": True}, Expected(state)
    ).failures == ["ranking"]
    row["state"]["place"] = "prefer:63000"
    assert planner_trials.score(row, Expected(state)).failures == ["ranking"]
    row["state"]["place"] = None
    row["state"]["time"] = {"start": "2012", "end": "2012"}
    assert planner_trials.score(row, Expected(state)).failures == ["filters"]
    summary = planner_trials._summary(
        [
            planner_trials.score(
                row, Expected(SearchState.model_validate(row["state"]))
            )
        ]
    )
    assert summary["correct"] == 1
    assert summary["correct_within_8s"] == 0


def test_recording_requires_both_identities(tmp_path, capsys):
    for flag, value in (("--image-digest", "a" * 64), ("--start-id", "one")):
        with pytest.raises(SystemExit):
            planner_trials.main(
                [str(tmp_path / "run"), flag, value], Planner([])
            )
        assert (
            "expected --image-digest and --start-id" in capsys.readouterr().err
        )


def test_resume_refuses_out_of_order_results(tmp_path):
    path = tmp_path / "run"
    path.write_text(json.dumps({"run": "one", "index": 1, "score": {}}) + "\n")
    with (
        path.open("rb") as stream,
        pytest.raises(ValueError, match="turn order"),
    ):
        planner_trials._read(stream, "one")


def test_unavailable_result_cannot_be_a_successful_recording():
    trial = groups()["en"][0].trials[0]
    recording = planner_trials.Recording(
        model_swap.Start.model_construct(request_count=0)
    )
    for calls in ([], [{"status": "timeout"}]):
        row = {"kind": "unavailable", "calls": calls}
        wrong = planner_trials.Score(["action"], [], 0, 0, False)
        recording.record(0, trial, row, "2026-01-01", wrong)
        assert recording.cases[-1].failed
        assert not recording.cases[-1].correct
        assert recording.cases[-1].replies == []


def test_doubt_with_the_wrong_notice_does_not_count():
    state = SearchState(topic="birds")
    expected = Expected(state, kind="record_question")
    row = {
        "kind": "record_question",
        "record": None,
        "notices": ["unexpected"],
        "latest_first": False,
        "calls": [],
        "state": state.model_dump(),
    }
    assert not planner_trials.score(row, expected).doubt


def test_hints_preserve_a_joint_requirement():
    state = SearchState(
        topic="birds", formats={"include": ["CSV", "XLS"], "mode": "all"}
    )
    model = Planner([{"kind": "refine", "roles": {"1": "also"}}])
    replay(
        model,
        RecordedTurn(query="PDF", state=state),
        production=True,
        hints=True,
    )
    assert (
        model.requests[0]["conditions"]["1"]["effects"]["also"]
        == "CSV and XLS and PDF"
    )


def test_hints_distinguish_lifting_a_limit_and_exclusion():
    state = SearchState(topic="birds", formats={"include": ["PDF"]})
    for query, role, effect in (
        ("Remove the PDF filter", "remove", "any format"),
        ("Exclude PDF", "exclude", "no PDF"),
    ):
        model = Planner([{"kind": "refine", "roles": {"1": role}}])
        turn = RecordedTurn(query=query, state=state)
        replay(model, turn, production=True, hints=True)
        assert model.requests[0]["conditions"]["1"]["effects"][role] == effect

    turn = RecordedTurn(query="PDF and CSV", state=state)
    model = Planner([{"kind": "refine", "roles": {"1": "only", "2": "only"}}])
    replay(model, turn, production=True, hints=True)
    assert all(
        "effects" not in slot
        for slot in model.requests[0]["conditions"].values()
    )


def test_replacement_at_same_address_requires_fresh_requests(
    tmp_path, monkeypatch, capsys
):
    from depositarai.model_policy import ANSWER_MODEL, ANSWER_MODEL_DIGEST
    from depositarai.transport.http import HTTPResponse, UrllibTransport

    sent = []
    paths = []

    def send(self, request, *, timeout, max_bytes):
        if request.method == "GET":
            body = {
                "models": [
                    {"name": ANSWER_MODEL, "digest": ANSWER_MODEL_DIGEST}
                ]
            }
        else:
            sent.append(request.body.decode())
            schema = json.loads(request.body)["format"]
            raw = model_reply(next(replies), schema)
            body = {
                "done": True,
                "done_reason": "stop",
                "message": {"content": raw},
            }
        return HTTPResponse(200, (), json.dumps(body).encode(), request.url)

    monkeypatch.setattr(UrllibTransport, "send", send)
    monkeypatch.setenv("SEARCH_API_ANSWER_ADDRESS", "http://127.0.0.1:11434")
    for start, image in enumerate("aaabbb", 1):
        path = tmp_path / str(start)
        paths.append(path)
        args = [
            str(path),
            "--image-digest",
            image * 64,
            "--start-id",
            str(start),
        ]
        fixture = list(answers())
        if start == 6:
            fixture[0] = fixture[2]
        replies = iter(fixture)
        planner_trials.main(args)
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        assert rows[0]["start_id"] == str(start)
        assert date.fromisoformat(rows[0]["capture_date"])
        assert rows[0]["image_digest"] == image * 64
        assert rows[0]["model_digest"] == ANSWER_MODEL_DIGEST
        assert rows[0]["request_count"] == 108
        assert date.fromisoformat(rows[1]["capture_date"])
        assert rows[1]["requests"] == [sent[-108]]
        assert json.loads(sent[-108])["keep_alive"] == -1
        assert rows[1]["decision"]["kind"] == "refine"
        assert rows[1]["replies"][0]["text"]
        with pytest.raises(FileExistsError):
            planner_trials.main(args)
    assert len(sent) == 648
    assert report(capsys)[-1]["correct"] == 107
    first, *rest = model_swap.compare(paths)
    assert first["mark"] == "new_differs"
    assert first["run"] == 6
    assert all(row["mark"] == "same" for row in rest)


def model_reply(reply, schema):
    answer = with_usual({"roles": {}, **reply}, schema)
    if "record" not in schema.get("anyOf", [schema])[0]["properties"]:
        answer.pop("record", None)
    return json.dumps(answer)

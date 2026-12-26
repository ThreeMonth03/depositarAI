"""Exercise the bilingual planner trials without a service."""

import json

import pytest

from depositarai.api.conversation.wire.types import SearchState
from depositarai.operations.evaluation import planner_trials
from depositarai.operations.evaluation.planner_cases import Expected, groups
from depositarai.operations.evaluation.turn_roles import RecordedTurn, replay


def answers():
    """Give the model's words and roles, before the program acts on them."""
    for zh in (True, False):
        for words in (
            ("冬天", "冬天") if zh else ("winter", "winter"),
            ("幼鳥", "幼鳥") if zh else ("Juveniles", "Young"),
        ):
            for topic in (*words, None):
                yield {
                    "kind": "refine",
                    "topic": topic,
                    "roles": {"1": "include"},
                }
        for role in ("include",) * 6 + (
            "remove",
            "remove",
            "exclude",
            "only",
            "only",
        ):
            yield {"kind": "refine", "roles": {"1": role}}
        yield {"kind": "refine"}
        for subject, kinds in (
            (
                "蝴蝶" if zh else "butterflies",
                ("replace", "replace", "new_search"),
            ),
            (
                "青蛙" if zh else "frogs",
                ("new_search", "new_search", "replace"),
            ),
        ):
            for kind in kinds:
                yield {"kind": kind, "topic": subject}
        for rank in (1, 2):
            for chosen in (None, rank, None):
                yield {"kind": "record_question", "record": chosen}


class Planner:
    def __init__(self, replies):
        self.replies = iter(replies)
        self.requests = []

    def generate(self, prompt, query, schema, **options):
        self.requests.append(json.loads(query))
        reply = next(self.replies)
        if isinstance(reply, BaseException):
            raise reply
        answer = {"topic": None, "roles": {}, **reply}
        if "record" in schema["properties"]:
            answer.setdefault("record", None)
        else:
            answer.pop("record", None)
        return {
            "status": "ok",
            "visible_output": json.dumps(answer),
            "model_http_ms": 3,
        }


def report(capsys):
    return [json.loads(line) for line in capsys.readouterr().out.splitlines()]


def test_all_groups_and_resume(tmp_path, capsys):
    suite = groups()
    assert [len(cases) for cases in suite.values()] == [10, 10]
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
    assert len(rest.requests) == 53
    assert len(rows) == 23
    assert rows[-1]["groups_passed"] == 20, rows
    assert rows[-1]["correct"] == 60
    assert rows[-1]["justified_doubts"] == 4
    assert rows[-1]["calls"] == 60
    assert rows[-1]["median_ms"] == rows[-1]["p95_ms"] == 3
    assert rows[-1]["correct_within_8s"] == 60
    assert len(path.read_text().splitlines()) == 60
    planner_trials.main([str(path)], Planner([]))
    assert report(capsys) == rows
    with pytest.raises(ValueError):
        planner_trials.main([str(path), "--format-hints"], Planner([]))


def test_bad_planner_loses_winter_and_guesses_a_record(tmp_path, capsys):
    replies = list(answers())
    replies[0] = replies[2]
    replies.insert(1, TimeoutError())
    replies[13] = {"kind": "refine", "roles": {"1": "unsure"}}
    replies[30] = replies[29]
    planner_trials.main([str(tmp_path / "run")], Planner(replies))
    rows = report(capsys)
    assert rows[0]["request"]["failures"] == ["topic", "notices"]
    assert "timeout" in rows[0]["paraphrase"]["failures"]
    assert rows[0]["change"]["failures"] == []
    assert rows[4]["request"]["failures"] == ["filters", "notices"]
    assert rows[9]["change"]["failures"] == ["record"]
    assert rows[-1]["groups_passed"] == 17


def test_retry_and_rank_use_production_decisions():
    first = groups()["en"][0].trials[0]
    model = Planner([{"kind": "broken"}, list(answers())[30]])
    row = replay(model, first.turn, production=True)
    assert [call["second_try"] for call in row["calls"]] == [None, "unusable"]
    assert planner_trials.score(row, first.expected).failures == []
    rank = groups()["en"][-1].trials[0]
    model = Planner([{"kind": "record_question"}])
    row = replay(model, rank.turn, production=True)
    assert row["record"] == 2


def test_only_the_variant_shows_applied_effects():
    state = SearchState(topic="birds", formats={"include": ["CSV"]})
    turn = RecordedTurn(query="PDF", state=state)
    reply = {"kind": "refine", "roles": {"1": "also"}}
    model = Planner([reply, reply])
    for hints in (False, True):
        replay(model, turn, production=True, hints=hints)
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

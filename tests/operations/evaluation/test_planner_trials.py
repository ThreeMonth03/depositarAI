"""Exercise the bilingual planner trials without a service."""

import json
from datetime import date

import pytest

from depositarai.api.conversation.wire.types import SearchState
from depositarai.operations.evaluation import model_swap, planner_trials
from depositarai.operations.evaluation.planner_cases import Expected, groups
from depositarai.operations.evaluation.turn_roles import RecordedTurn, replay

ROLES = ("include",) * 6 + ("remove", "remove", "exclude", "only", "only")


def answers():
    """Give the model's words and roles, before the program acts on them."""
    yield from _group("冬天", "冬天", "幼鳥", "幼鳥", "蝴蝶", "青蛙")
    yield from _group(
        "winter", "winter", "Juveniles", "Young", "butterflies", "frogs"
    )


def _group(*words):
    season, again, young, other_young, switched, restarted = words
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
    for line in path.read_text().splitlines():
        assert date.fromisoformat(json.loads(line)["capture_date"])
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
    # A missing subject word fails the topic check. No condition was lost.
    assert rows[0]["request"]["failures"] == ["topic"]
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


def test_replacement_at_same_address_requires_fresh_requests(
    tmp_path, monkeypatch, capsys
):
    from depositarai.model_policy import PLANNER_MODEL, PLANNER_MODEL_DIGEST
    from depositarai.transport.http import HTTPResponse, UrllibTransport

    sent = []
    paths = []

    def send(self, request, *, timeout, max_bytes):
        if request.method == "GET":
            body = {
                "models": [
                    {"name": PLANNER_MODEL, "digest": PLANNER_MODEL_DIGEST}
                ]
            }
        else:
            sent.append(request.body.decode())
            raw = model_reply(next(replies), json.loads(request.body))
            body = {
                "done": True,
                "done_reason": "stop",
                "message": {"content": raw},
            }
        return HTTPResponse(200, (), json.dumps(body).encode(), request.url)

    monkeypatch.setattr(UrllibTransport, "send", send)
    monkeypatch.setenv("SEARCH_API_ANSWER_ADDRESS", "http://127.0.0.1:11434")
    for start, image in enumerate("aabb", 1):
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
        if start == 4:
            fixture[0] = fixture[2]
        replies = iter(fixture)
        planner_trials.main(args)
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        assert rows[0]["start_id"] == str(start)
        assert date.fromisoformat(rows[0]["capture_date"])
        assert rows[0]["image_digest"] == image * 64
        assert rows[0]["model_digest"] == PLANNER_MODEL_DIGEST
        assert rows[0]["request_count"] == 60
        assert date.fromisoformat(rows[1]["capture_date"])
        assert rows[1]["requests"] == [sent[-60]]
        assert json.loads(sent[-60])["keep_alive"] == -1
        assert rows[1]["decision"]["kind"] == "refine"
        assert rows[1]["replies"][0]["text"]
        with pytest.raises(FileExistsError):
            planner_trials.main(args)
    assert len(sent) == 240
    assert report(capsys)[-1]["correct"] == 59
    first, *rest = model_swap.compare(paths)
    assert first["mark"] == "new_differs"
    assert first["run"] == 4
    assert all(row["mark"] == "same" for row in rest)


def model_reply(reply, body):
    answer = {"topic": None, "roles": {}, **reply}
    if "record" in body["format"]["properties"]:
        answer.setdefault("record", None)
    else:
        answer.pop("record", None)
    return json.dumps(answer)

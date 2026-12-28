"""Replay recorded turns with a fake planner."""

import json
from datetime import date
from types import SimpleNamespace

import pytest

from depositarai.model_policy import PLANNER_MODEL, PLANNER_MODEL_DIGEST
from depositarai.operations.evaluation import turn_roles

DATASET = "00000000-0000-4000-8000-000000000001"
STATE = {"topic": "水獺", "time": {"start": "2010", "end": "2014"}}
TURNS = (
    {
        "id": "new",
        "query": "找 2016年以後花蓮的水獺，不要 PDF",
        # Keys the program does not know stay out of the request.
        "expected": {"answer": "never sent"},
    },
    {
        "id": 2,
        "query": "any year is fine",
        "state": STATE,
        "shown": [
            {"rank": 1, "dataset_id": DATASET, "title": "Otter sightings"}
        ],
    },
)
REPLIES = (
    {
        "kind": "new_search",
        "roles": {"1": "include", "2": "unsure", "3": "exclude"},
        "topic": "水獺",
    },
    {
        "kind": "refine",
        "roles": {"1": "remove"},
        "topic": None,
        "record": None,
    },
)


class FakePlanner:
    def __init__(self, *outputs):
        self.outputs = list(outputs)
        self.requests = []

    def generate(self, prompt, query, schema, **options):
        self.requests.append((json.loads(query), schema))
        status, text = self.outputs.pop(0)
        return {
            "status": status,
            "visible_output": text,
            "model_http_ms": 7.5,
            "done": True,
            "done_reason": "length" if status == "incomplete" else "stop",
        }


def run(tmp_path, turns, planner, *options):
    source, target = tmp_path / "turns.jsonl", tmp_path / "out.jsonl"
    source.write_text(
        "".join(json.dumps(turn, ensure_ascii=False) + "\n" for turn in turns),
        encoding="utf-8",
    )
    assert turn_roles.main([str(source), str(target), *options], planner) == 0
    return [json.loads(line) for line in target.read_text().splitlines()]


def test_writes_state_notices_and_raw_reply(tmp_path):
    raw = [json.dumps(reply, ensure_ascii=False) for reply in REPLIES]
    planner = FakePlanner(*(("ok", text) for text in raw))
    first, second = run(tmp_path, TURNS, planner)
    assert date.fromisoformat(first["capture_date"])
    assert date.fromisoformat(second["capture_date"])

    assert first["id"] == "new" and first["error"] is None
    assert first["state"]["topic"] == "水獺"
    assert first["state"]["time"]["start"] == "2016"
    assert first["state"]["formats"]["exclude"] == ["PDF"]
    assert "place" not in first["state"]
    assert first["notices"] == ["未套用的條件：花蓮。"]
    assert {n: m["placed"] for n, m in first["mentions"].items()} == {
        "1": "state",
        "2": "notice",
        "3": "state",
    }
    assert first["raw"] == raw[0]
    assert first["model_ms"] == 7.5

    assert second["state"]["time"] is None
    assert second["state"]["topic"] == "水獺"
    assert second["notices"] == []
    assert first["changes"] is None
    assert second["changes"]["removed"]["time"] == STATE["time"]
    sent = [request for request, _ in planner.requests]
    assert "never sent" not in json.dumps(sent)
    assert sent[1]["shown"] == {"1": "Otter sightings"}


@pytest.mark.parametrize("production", [False, True])
@pytest.mark.parametrize("cut", [False, True])
def test_replay_uses_only_a_complete_plan_at_the_limit(production, cut):
    raw = json.dumps(REPLIES[0])
    planner = FakePlanner(
        ("incomplete", raw[:-1] if cut else raw), ("ok", raw)
    )
    result = turn_roles.replay(
        planner,
        turn_roles.RecordedTurn(query=TURNS[0]["query"]),
        production=production,
    )
    assert len(planner.requests) == (2 if production and cut else 1)
    if cut and not production:
        assert result["error"] == "planner_incomplete"
    else:
        assert result["state"]["topic"] == "水獺"
        assert result.get("error") is None


@pytest.mark.parametrize("production", [False, True])
def test_replay_offers_counts_with_and_without_a_search(production):
    planner = FakePlanner(
        ("ok", json.dumps({"kind": "count", "topic": None, "roles": {}})),
        ("ok", json.dumps({**REPLIES[1], "kind": "count", "roles": {}})),
    )
    for turn in (
        {"query": "How many datasets?"},
        {**TURNS[1], "query": "How many of those are there?"},
    ):
        result = turn_roles.replay(
            planner,
            turn_roles.RecordedTurn.model_validate(turn),
            production=production,
        )
        _, schema = planner.requests[-1]
        first = schema.get("anyOf", [schema])[0]
        kinds = first["properties"]["kind"]["enum"]
        assert "count" in kinds
        assert ("years" in kinds) == ("state" not in turn)
        assert result["kind"] == "count"
        if production:
            assert result["count_scope"]["topic"] == turn.get("state", {}).get(
                "topic", ""
            )
            assert (
                result["state"]
                == turn_roles.RecordedTurn.model_validate(
                    turn
                ).state.model_dump()
            )


def test_publisher_replay_uses_only_the_labels_of_this_turn(tmp_path):
    query = "tides published by Bay Lab"
    catalog = {"publisher": ["Bay Lab", "Bay Lab East", "Private label"]}
    reply = {"kind": "new_search", "topic": "tides", "roles": {"1": "include"}}
    planner = FakePlanner(*[("ok", json.dumps(reply))] * 2)
    first, second = run(
        tmp_path,
        [{"query": query, "catalog": catalog}, {"query": query}],
        planner,
    )
    assert first["state"]["publisher"]["include"] == ["Bay Lab"]
    assert first["mentions"]["1"]["placed"] == "state"
    assert "publisher" not in second["state"]
    assert second["mentions"]["1"]["placed"] == "notice"
    sent = planner.requests[0][0]
    assert sent["conditions"]["1"]["phrase"] == "published by Bay Lab"
    assert "Private label" not in json.dumps(planner.requests)


def test_order_comes_from_the_raw_reply_including_roles(tmp_path, capsys):
    reply = {
        "topic": "水獺",
        "kind": "new_search",
        "roles": REPLIES[0]["roles"],
    }
    reordered = {**reply, "roles": dict(reversed(reply["roles"].items()))}
    planner = FakePlanner(
        ("ok", json.dumps(reply)),
        ("ok", json.dumps(reordered)),
        ("ok", json.dumps(REPLIES[0])),
    )
    first, second, third = run(tmp_path, [TURNS[0]] * 3, planner)
    assert first["field_order"] == ["topic", "kind", "roles"]
    assert second["role_order"] == ["3", "2", "1"]
    assert third["field_order"] == ["kind", "roles", "topic"]
    assert "field_mismatches=1 role_mismatches=1" in capsys.readouterr().err


def test_rotation_moves_every_enum_and_keeps_its_members(tmp_path):
    raw = json.dumps(REPLIES[0])
    plain, turned = FakePlanner(("ok", raw)), FakePlanner(("ok", raw))
    run(tmp_path, TURNS[:1], plain)
    (tmp_path / "out.jsonl").unlink()
    run(tmp_path, TURNS[:1], turned, "--rotate-enums", "1")
    (before,), (after,) = (
        [schema["properties"] for _, schema in planner.requests]
        for planner in (plain, turned)
    )
    old, new = before["kind"]["enum"], after["kind"]["enum"]
    assert new == [*old[1:], old[0]]
    for number, role in before["roles"]["properties"].items():
        moved = after["roles"]["properties"][number]["enum"]
        assert moved == [*role["enum"][1:], role["enum"][0]]


@pytest.mark.parametrize(
    ("status", "text", "error"),
    [
        ("incomplete", '{"kind": "new_sea', "planner_incomplete"),
        ("ok", "I cannot do that.", "planner_invalid_output"),
        ("ok", "[]", "planner_invalid_output"),
        (
            "ok",
            '{"kind": "refine", "roles": {}, "topic": null}',
            "planner_invalid_output",
        ),
    ],
)
def test_unreadable_reply_keeps_the_state_and_names_the_conditions(
    tmp_path, status, text, error
):
    turn = {"query": "改成 2016", "state": STATE}
    (row,) = run(tmp_path, [turn], FakePlanner((status, text)))
    assert row["error"] == error
    assert row["raw"] == text
    assert row["state"]["time"]["start"] == "2010"
    assert row["notices"] == ["未套用的條件：2016。"]


def test_reports_turns_without_a_clock(tmp_path, capsys):
    raw = json.dumps({"kind": "new_search", "topic": "x", "roles": {}})
    clock = {
        "reference_time": "2025-06-18T09:00:00+08:00",
        "timezone": "Asia/Taipei",
    }
    turns = [{"query": "去年"}, {"query": "去年", "context": clock}]
    run(tmp_path, turns, FakePlanner(("ok", raw), ("ok", raw)))
    assert "without_clock=1" in capsys.readouterr().err


def test_default_planner_sends_one_constrained_request(tmp_path, monkeypatch):
    requests = []

    def send(request, **_):
        if request.method == "GET":
            model = {"name": PLANNER_MODEL, "digest": PLANNER_MODEL_DIGEST}
            body = {"models": [model]}
        else:
            requests.append(json.loads(request.body))
            content = json.dumps(REPLIES[0], ensure_ascii=False)
            body = {
                "done": True,
                "done_reason": "stop",
                "message": {"content": content},
            }
        return SimpleNamespace(status=200, body=json.dumps(body).encode())

    monkeypatch.setattr(
        turn_roles,
        "ModelTransport",
        lambda *_, **__: SimpleNamespace(send=send),
    )
    (row,) = run(tmp_path, TURNS[:1], None)
    (request,) = requests
    assert request["format"]["properties"]["kind"]["enum"][0] == "clarify"
    assert row["error"] is None
    assert row["state"]["time"]["start"] == "2016"


def test_never_overwrites_an_earlier_result(tmp_path):
    (tmp_path / "out.jsonl").write_text("earlier")
    with pytest.raises(FileExistsError):
        run(tmp_path, TURNS[:1], FakePlanner())

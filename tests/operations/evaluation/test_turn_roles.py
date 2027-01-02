"""Replay recorded turns with a fake planner."""

import asyncio
import json
import time
from datetime import date
from types import SimpleNamespace

import pytest

from depositarai.api.conversation import conversation_backend
from depositarai.api.conversation.actions import apply_plan
from depositarai.api.conversation.context import TurnContext
from depositarai.api.conversation.message import Judged, ReadMessage
from depositarai.api.conversation.planning import PlanSearch, catalog_kinds
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.api.retrieval.engine import RetrievalEngine
from depositarai.api.retrieval.facets import FacetLabels
from depositarai.model_policy import (
    ANSWER_MODEL,
    ANSWER_MODEL_DIGEST,
    QUESTION_MODEL,
    QUESTION_MODEL_DIGEST,
)
from depositarai.operations.evaluation import turn_roles
from tests.support.dataset_fixtures import ConversationFixture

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


@pytest.mark.parametrize("production", [False, True])
@pytest.mark.parametrize(
    ("query", "support", "place", "topic"),
    [
        ("Yilan first", False, None, "Yilan birds"),
        ("Yilan first", True, "prefer:10002", "birds"),
        ("Yilan only", False, "county:10002", "birds"),
    ],
)
def test_replay_uses_the_sites_area_choices(
    monkeypatch, production, query, support, place, topic
):
    monkeypatch.setattr(FacetLabels, "supports_place", support)
    backend = ConversationFixture()
    backend.plan = {"kind": "refine", "roles": {"1": "include"}}
    settings = backend.retrieval_settings
    request = TurnRequest(query=query, state={"topic": "birds"})
    now = time.monotonic()
    context = TurnContext(
        settings,
        backend,
        RetrievalEngine(backend, settings),
        request,
        "test",
        arrived=now,
        started=now,
    )
    _, read = asyncio.run(ReadMessage().run(context, request))
    judged = Judged(read, catalog_kinds(read.state, []))
    _, decision = asyncio.run(PlanSearch().decide(context, judged, []))
    site = apply_plan(request, decision).state
    assert (site.place, site.topic) == (place, topic)

    ((_, sent, _),) = backend.calls
    raw = json.dumps({**backend.plan, "topic": None})
    planner = FakePlanner(("ok", raw))
    (turn,) = turn_roles.read_turns(
        [json.dumps({**request.model_dump(), "supports_place": support})]
    )
    row = turn_roles.replay(planner, turn, production=production)
    assert planner.requests == [
        (json.loads(sent["message"]), sent["reply_schema"])
    ]
    assert row["state"] == site.model_dump()
    assert row["places_reread"] is False


@pytest.mark.parametrize("production", [False, True])
def test_old_turn_keeps_its_reading_and_marks_it(production):
    (turn,) = turn_roles.read_turns(
        ['{"query":"Yilan first","state":{"topic":"birds"}}']
    )
    raw = '{"kind":"refine","topic":null,"roles":{"1":"include"}}'
    row = turn_roles.replay(
        FakePlanner(("ok", raw)), turn, production=production
    )
    assert row["state"]["place"] == "prefer:10002"
    assert row["places_reread"] is True


@pytest.mark.parametrize("production", [False, True])
def test_replay_ends_a_limit_that_no_phrase_names(production):
    turn = turn_roles.RecordedTurn(query="年代隨緣", state=STATE)
    raw = json.dumps(
        {
            "kind": "refine",
            "topic": None,
            "roles": {},
            "limits": {"period": "remove"},
        }
    )
    row = turn_roles.replay(
        FakePlanner(("ok", raw)), turn, production=production
    )
    assert row["state"]["time"] is None


@pytest.mark.parametrize("production", [False, True])
def test_empty_choice_changes_the_menu_and_the_search(production):
    turn = turn_roles.RecordedTurn.model_validate(
        {
            "query": "English datasets",
            "state": {"topic": "birds"},
            "supports_place": True,
            "empty_choices": ["language"],
        }
    )
    raw = '{"kind":"refine","topic":null,"roles":{"1":"include"}}'
    planner = FakePlanner(("ok", raw))
    row = turn_roles.replay(planner, turn, production=production)
    message, _ = planner.requests[0]
    assert "only" not in message["conditions"]["1"]["roles"]
    assert not row["state"].get("language")


@pytest.mark.parametrize("production", [False, True])
def test_replay_uses_the_map_and_the_pending_question(production):
    turn = turn_roles.RecordedTurn.model_validate(
        {
            **TURNS[1],
            "query": "the winter one",
            "map_area": "county:10002",
            "record_question": "Who made it?",
        }
    )
    raw = json.dumps(
        {
            "kind": "record_question",
            "topic": "winter",
            "roles": {},
            "record": None,
            "limits": {"period": "keep", "place": "keep"},
        }
    )
    planner = FakePlanner(("ok", raw))
    row = turn_roles.replay(planner, turn, production=production)
    message, _ = planner.requests[0]
    assert message["open_question"] == "Who made it?"
    assert "place" in message["search"]
    assert row["kind"] == "record_question"


@pytest.mark.parametrize("production", [False, True])
def test_replay_preserves_a_publisher_collision(production):
    (turn,) = turn_roles.read_turns(
        [
            json.dumps(
                {
                    "query": "tides published by Bay Lab",
                    "catalog": {"publisher": ["Bay Lab"]},
                    "publisher_names": {"bay lab": []},
                }
            )
        ]
    )
    raw = '{"kind":"new_search","topic":"tides","roles":{"1":"include"}}'
    planner = FakePlanner(("ok", raw))
    row = turn_roles.replay(planner, turn, production=production)
    assert "publisher" not in row["state"]
    assert "only" not in planner.requests[0][0]["conditions"]["1"]["roles"]


@pytest.mark.parametrize("production", [False, True])
def test_replay_leaves_a_name_in_the_subject(production):
    (turn,) = turn_roles.read_turns(['{"query": "2020年的中文教學"}'])
    plan = {"topic": "中文教學", "roles": {"1": "include", "2": "topic"}}
    for kind in ("new_search", "count") if production else ("new_search",):
        planner = FakePlanner(("ok", json.dumps({"kind": kind, **plan})))
        row = turn_roles.replay(planner, turn, production=production)
        state = row["count_scope"] if kind == "count" else row["state"]
        assert state["topic"] == "中文教學"
        assert state["time"] == {"start": "2020", "end": "2020"}
        assert row["notices"] == []
        json.dumps(row)


@pytest.mark.parametrize("production", [False, True])
@pytest.mark.parametrize(
    "fields",
    [
        {"previous_dataset_ids": [DATASET]},
        {"shown": TURNS[1]["shown"]},
        {"map_area": "county:10002"},
        {"overruled": True},
    ],
)
def test_replay_offers_counts_only_when_the_site_can(fields, production):
    (turn,) = turn_roles.read_turns(
        [json.dumps({"query": "waterbirds", **fields})]
    )
    answer = {"kind": "new_search", "topic": "waterbirds", "roles": {}}
    if turn.shown:
        answer["record"] = None
    raw = json.dumps(answer)
    planner = FakePlanner(("ok", raw))
    turn_roles.replay(planner, turn, production=production)
    _, schema = planner.requests[0]
    kinds = schema.get("anyOf", [schema])[0]["properties"]["kind"]["enum"]
    assert "count" not in kinds
    assert ("clarify" not in kinds) == fields.get("overruled", False)


@pytest.mark.parametrize("production", [False, True])
@pytest.mark.parametrize("query", ["birds-2017.csv", "水位-2017.csv"])
def test_exact_reference_skips_the_planner(production, query):
    turn = turn_roles.RecordedTurn(
        query=query, reference_ids=[DATASET], supports_place=True
    )
    raw = '{"kind":"new_search","topic":"elsewhere","roles":{}}'
    planner = FakePlanner(("ok", raw))
    row = turn_roles.replay(planner, turn, production=production)
    assert planner.requests == []
    assert row["kind"] == "new_search"
    assert row["state"]["topic"] == query
    assert row["exact_ids"] == [DATASET]
    assert row["notices"] == []
    if production:
        assert row["calls"] == []
    else:
        assert row["model_ms"] == 0
        assert row["raw"] is None
        assert row["error"] is None


def test_first_turn_has_no_previous_search_or_pending_question():
    turn = turn_roles.RecordedTurn(
        query="birds in PDF", record_question="Who?"
    )
    raw = '{"kind":"new_search","topic":"birds","roles":{"1":"include"}}'
    for production in (True, False):
        planner = FakePlanner(("ok", raw))
        turn_roles.replay(planner, turn, production=production, hints=True)
        message, _ = planner.requests[0]
        assert "open_question" not in message
        assert "effects" not in message["conditions"]["1"]


@pytest.mark.parametrize("production", [False, True])
@pytest.mark.parametrize("state", [{}, STATE])
def test_replay_asks_the_model_that_the_site_would_ask(
    monkeypatch, production, state
):
    asked = []

    def client(request):
        asked.append(request.follow_up)
        return FakePlanner(("ok", "{}"))

    monkeypatch.setattr(turn_roles, "planner_client", client)
    turn = turn_roles.RecordedTurn(query="owls", state=state)
    turn_roles.replay(None, turn, production=production)
    # The site asks once more after an unreadable reply.
    assert asked == [bool(state)] * (1 + production)


@pytest.mark.parametrize("production", [False, True])
def test_replay_asks_only_the_planner_that_it_is_given(
    monkeypatch, production
):
    monkeypatch.delattr(turn_roles, "planner_client")
    planner = FakePlanner(*[("ok", "{}")] * (1 + production))
    turn = turn_roles.RecordedTurn(query="owls", state=STATE)
    turn_roles.replay(planner, turn, production=production)
    assert len(planner.requests) == 1 + production


def test_replay_skips_blank_lines():
    [turn] = turn_roles.read_turns(["  ", '{"query":"birds"}', "\n"])
    assert turn.query == "birds"


def test_help_names_every_record_field(capsys):
    with pytest.raises(SystemExit):
        turn_roles.main(["--help"])
    help_text = capsys.readouterr().out
    assert all(
        name in help_text for name in turn_roles.RecordedTurn.model_fields
    )


@pytest.mark.parametrize("production", [False, True])
def test_a_reference_that_reached_the_planner_has_no_conditions(production):
    (turn,) = turn_roles.read_turns(
        [
            json.dumps(
                {
                    "query": "birds-2017.csv",
                    "reference_ids": [DATASET],
                    "overruled": True,
                }
            )
        ]
    )
    raw = '{"kind":"new_search","topic":"birds-2017.csv","roles":{}}'
    planner = FakePlanner(("ok", raw))
    turn_roles.replay(planner, turn, production=production)
    message, _ = planner.requests[0]
    assert message["conditions"] == {}


def test_writes_state_notices_and_raw_reply(tmp_path):
    raw = [json.dumps(reply, ensure_ascii=False) for reply in REPLIES]
    planner = FakePlanner(*(("ok", text) for text in raw))
    first, second = run(tmp_path, TURNS, planner)
    assert date.fromisoformat(first["capture_date"])
    assert date.fromisoformat(second["capture_date"])

    assert first["id"] == "new" and first["error"] is None
    assert first["places_reread"] is True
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


@pytest.mark.parametrize(
    "envelope", [{"visible_characters": 8193}, {"done": None}]
)
def test_production_retries_an_unconfirmed_plan(envelope):
    raw = json.dumps(REPLIES[0])
    planner = FakePlanner(("incomplete", raw), ("ok", raw))
    original = planner.generate

    def unconfirmed(*args, **kwargs):
        return {**original(*args, **kwargs), **envelope}

    planner.generate = unconfirmed
    result = turn_roles.replay(
        planner,
        turn_roles.RecordedTurn(query=TURNS[0]["query"]),
        production=True,
    )
    assert len(planner.requests) == 2
    assert result["state"]["topic"] == "水獺"


@pytest.mark.parametrize("production", [False, True])
def test_replay_offers_counts_with_and_without_a_search(production):
    first = {"kind": "count", "topic": None, "roles": {}}
    second = {**first, "record": None, "limits": {"period": "keep"}}
    planner = FakePlanner(
        ("ok", json.dumps(first)), ("ok", json.dumps(second))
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


@pytest.mark.parametrize(
    ("api", "name", "digest", "think"),
    [
        ("", ANSWER_MODEL, ANSWER_MODEL_DIGEST, "low"),
        ("ollama", QUESTION_MODEL, QUESTION_MODEL_DIGEST, False),
    ],
)
def test_default_planner_sends_one_constrained_request(
    tmp_path, monkeypatch, api, name, digest, think
):
    monkeypatch.setenv("SEARCH_API_QUESTION_API", api)
    requests = []

    def send(request, **_):
        if request.method == "GET":
            body = {"models": [{"name": name, "digest": digest}]}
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
        conversation_backend,
        "ModelTransport",
        lambda role, **_: SimpleNamespace(
            send=send, role=role if api else "answer", pinned=True
        ),
    )
    (row,) = run(tmp_path, TURNS[:1], None)
    (request,) = requests
    assert (request["model"], request["think"]) == (name, think)
    assert request["format"]["properties"]["kind"]["enum"][0] == "clarify"
    assert row["error"] is None
    assert row["state"]["time"]["start"] == "2016"


def test_never_overwrites_an_earlier_result(tmp_path):
    (tmp_path / "out.jsonl").write_text("earlier")
    with pytest.raises(FileExistsError):
        run(tmp_path, TURNS[:1], FakePlanner())

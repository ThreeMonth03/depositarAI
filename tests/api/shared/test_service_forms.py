"""Send every kind of request to a service, and check what it may refuse."""

import json
from functools import partial
from typing import get_args
from unittest.mock import patch

import pytest

from depositarai.api import check_model_service
from depositarai.api.conversation.agents import ask as agents
from depositarai.api.conversation.catalog_counts import catalog_kinds
from depositarai.api.conversation.conversation_backend import (
    ConversationBackend,
)
from depositarai.api.conversation.overview import ask as overview
from depositarai.api.conversation.turn import ask as planning
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.turn.reply import (
    Reading,
    read_list,
    read_reply,
)
from depositarai.api.conversation.turn.roles import KINDS
from depositarai.api.conversation.wire.types import (
    MAX_SAVED_SEARCHES,
    SearchState,
    TurnRequest,
)
from depositarai.api.shared.answer_model import ReplyError, closed_object
from depositarai.api.shared.model_service import ModelService
from depositarai.api.shared.model_transport import ModelTransport
from depositarai.api.shared.service_schema import (
    done_reason,
    service_form,
    with_empty_fields,
)
from depositarai.api.shared.stages import ModelStage
from depositarai.catalog.presentation import PublicKey
from depositarai.conditions import fact_question
from depositarai.ollama import MAX_VISIBLE_CHARS, AnswerModelClient
from depositarai.scope_classifier import (
    OllamaAdapterError,
    OllamaScopeClassifier,
)
from depositarai.transport.http import HTTPResponse
from tests.api.conversation.fixtures.agents import Site
from tests.api.conversation.test_conversation_backend import OPINION, TASKS
from tests.support.dataset_fixtures import IDS
from tests.support.model_requests import ADDRESS, OurModel, dispatch
from tests.support.overview_fixtures import dataset
from tests.support.service_forms import (
    MAX_LEVELS,
    faults,
    fitting,
    outside,
    size,
    strict_reply,
)

from .test_model_service import PLAN, completion

SERVICE = ModelService(ADDRESS, "test", temperature="none")
FIRST, RAIN = SearchState(), SearchState(topic="rain")
RAIN_IN_2019 = RAIN.updated({"time": {"start": "2019", "end": "2019"}})
QUERY = "rain CSV 2022"
NOTHING = planning.Before()
BEFORE = planning.Before("Which year?", [SearchState(topic="birds")])


def plan(query, state=FIRST, shown=None, before=NOTHING, kinds=KINDS):
    """Ask the planner as a search does, which also reads the reply."""
    shown, mentions = shown or {}, read_mentions(query)
    request = planning.planner_request(
        query, state, mentions, shown, before=before, allowed=kinds
    )
    reading = Reading(allowed=kinds, earlier=before.searches)

    def ask(model):
        return read_reply(
            planned(request, model), query, state, mentions, shown, reading
        )

    return ask


def planned(request, model):
    reply = dispatch("conversation_plan", request.model_dump(), model)
    if "reply" not in reply:
        raise ValueError(reply["error"])
    return reply["reply"]


def which_list(model):
    asked = "The birds?", "rain", ["birds"]
    reply = planned(planning.list_request(*asked), model)
    return read_list(reply, *asked)


def agent_requests():
    """The agent itself checks its replies, and tells the model a mistake."""
    site, turn = Site(), TurnRequest(query="rain")
    known = site.extensions
    for left in (4, 0):
        step = agents.step_request(
            turn, known.agents["helper"], known.tools, [], left
        )
        yield f"agent with {left} uses", partial(dispatch, agents.STEP, step)


def choice_of_an_agent(model):
    known = Site().extensions.agents
    request = agents.choice_request(TurnRequest(query="rain"), known)
    return dispatch(agents.CHOOSE, request, model)


def subject(model, keys=()):
    transport = ModelTransport("scope", transport=model)
    return OllamaScopeClassifier(transport=transport).assess(
        "rain 123", public_keys=keys
    )


def summary(model):
    """Return the sentences that a visitor sees about two datasets."""
    payload = {
        "query": "rain",
        "catalog_manifest_sha256": "b" * 64,
        "dataset_ids": IDS[:2],
        "output_language": "en",
    }
    client = AnswerModelClient(ModelTransport("summary", transport=model))
    records = [dataset(title, description=title) for title in ("Rain", "Fog")]
    with (
        patch.object(overview.Summary, "records", lambda *_: records),
        patch.object(overview.Summary, "check_eligibility"),
    ):
        reply = overview.generate(payload, client, object())
    return [sentence["text"] for sentence in reply["sentences"]]


def facts(ask, model):
    prompt, schema = ask(fact_question.ITEMS)
    client = AnswerModelClient(ModelTransport("answer", transport=model))
    return client.generate(prompt, "{}", schema)


def of_install(*roles, model):
    if found := check_model_service.fault(roles, SERVICE, model):
        raise ValueError(found)


KINDS = {
    **{
        name: partial(dispatch, operation, payload)
        for name, (operation, payload, _, _) in TASKS.items()
    },
    "check without a scope model": partial(dispatch, "scope", OPINION),
    "check of the subject": subject,
    "check with a known name": partial(
        subject, keys=[PublicKey("123", "id", "rain")]
    ),
    "first plan": plan("rain"),
    "plan of a count": plan(
        "How many datasets?", kinds=catalog_kinds(FIRST, ())
    ),
    "plan with filters": plan(QUERY),
    "plan of a follow-up": plan(QUERY, RAIN, {1: "Birds"}, BEFORE),
    "plan about a limit": plan("CSV, let the years go", RAIN_IN_2019),
    "largest plan": plan(
        "CSV PDF XLSX JSON XML SHP KML 2010 2011 2012 2013 2014 Taipei",
        RAIN,
        dict.fromkeys(range(1, planning.MAX_SHOWN_RECORDS + 1), "Birds"),
        planning.Before(None, [RAIN] * MAX_SAVED_SEARCHES),
    ),
    "choice of a list": which_list,
    "choice of an agent": choice_of_an_agent,
    "summary": summary,
    "install, answer": lambda model: of_install(
        "question", "answer", "summary", model=model
    ),
    "install, scope": lambda model: of_install("scope", model=model),
}
AGENTS = dict(agent_requests())
# At night our own model gets these, but their forms suit a service too.
FACTS = {
    f"{ask.__name__} of facts": partial(facts, ask)
    for ask in (fact_question.search, fact_question.check)
}
# These steps drop only the part of a reply that breaks a limit.
CHECK_PARTS = ("translation", "translation into English", "summary")


class StrictModel(OurModel):
    """Refuse what a service may refuse, and give one reply that is wrong."""

    def __init__(self, wrong=None, place=0):
        super().__init__("")
        self.wrong, self.place = wrong, place

    def send(self, request, **_limits):
        body = json.loads(request.body)
        form = body["response_format"]["json_schema"]["schema"]
        value = fitting(form)
        if "decision" in value:
            value["decision"] = "search"
        if self.wrong and len(self.requests) == self.place:
            value = self.wrong
        text = value if type(value) is str else json.dumps(value)
        answer = strict_reply(body, completion(text))
        self.requests.append((request.url, body))
        return HTTPResponse(answer.status, (), answer.body, request.url)


@pytest.fixture
def full_forms(monkeypatch):
    """Use the service for each role, and keep the forms before the change."""
    forms = []
    request = ModelService.request

    def kept(service, asked):
        forms.append(asked["format"])
        return request(service, asked)

    monkeypatch.setattr(ModelService, "request", kept)
    monkeypatch.setattr(
        ModelService, "from_environment", lambda _role: SERVICE
    )
    return forms


@pytest.mark.parametrize("kind", KINDS | AGENTS | FACTS)
def test_no_request_has_what_a_service_may_refuse(kind, full_forms):
    model = StrictModel()
    (KINDS | AGENTS | FACTS)[kind](model)
    assert model.requests
    for _, body in model.requests:
        assert body.keys() == {
            "model",
            "messages",
            "response_format",
            "max_completion_tokens",
        }
        form = body["response_format"]["json_schema"]
        assert form["strict"] is True
        assert faults(form["schema"]) == []


@pytest.mark.parametrize("kind", [k for k in KINDS if k not in CHECK_PARTS])
def test_a_reply_outside_the_full_form_is_never_used(kind, full_forms):
    KINDS[kind](StrictModel())
    for place, form in enumerate([*full_forms]):
        for bound, value in outside(form):
            wrong = {"reply": value} if "anyOf" in form else value
            model = StrictModel(wrong, place)
            try:
                used = KINDS[kind](model)
            except (ValueError, OllamaAdapterError):
                used = None
            # Without its numbers, the check of the subject finds no dataset.
            assert used in (None, {}, {"decision": "search"}), (bound, value)
            assert len(model.requests) == place + 1


def entry(contains="covers rain", source=1, **more):
    return {"source": source, "contains": contains, "match": "yes", **more}


GOOD, LONG = entry(), "covers " + "x" * 240
RAIN_TEXT, FOG_NAME = "“Rain” covers rain.", "“Fog”."


@pytest.mark.parametrize(
    ("kind", "reply", "used"),
    [
        (
            "translation into English",
            {"topic_en": ["rain", "x" * 129, ""]},
            {"topic_en": ["rain"]},
        ),
        (
            "translation into English",
            {"topic_en": ["rain", "fog", "hail", "snow"]},
            {"topic_en": ["rain", "fog", "hail"]},
        ),
        ("translation", {"topic_zh": "雨" * 257}, {"topic_zh": None}),
        (
            "summary",
            {"datasets": [GOOD, entry(LONG, 2)]},
            [RAIN_TEXT, FOG_NAME],
        ),
        (
            "summary",
            {"datasets": [GOOD, entry("", 2)]},
            [RAIN_TEXT, FOG_NAME],
        ),
        ("summary", {"datasets": [GOOD, entry(source=9)]}, [RAIN_TEXT]),
        ("summary", {"datasets": [GOOD] * 4}, [RAIN_TEXT]),
        ("summary", {"datasets": []}, []),
        # Another shape is no reply at all.
        ("summary", {"datasets": [GOOD | {"extra": 1}]}, []),
        ("summary", {"datasets": [GOOD, {"source": 2}]}, []),
        ("summary", {"datasets": [entry(source="1")]}, []),
    ],
)
def test_one_part_over_a_limit_costs_only_that_part(
    kind, reply, used, full_forms
):
    assert KINDS[kind](StrictModel(reply)) == used


@pytest.mark.parametrize("kind", CHECK_PARTS)
def test_a_step_that_checks_its_parts_shows_none_over_a_limit(
    kind, full_forms
):
    KINDS[kind](StrictModel())
    [form] = full_forms
    for bound, value in outside(form):
        used = KINDS[kind](StrictModel(value))
        seen = json.dumps(used)
        assert "x" * 129 not in seen and len(seen) < 120, (bound, seen)


def test_an_agent_corrects_only_a_reply_over_a_limit(full_forms):
    ask = AGENTS["agent with 4 uses"]
    use = {"tool": "echo", "input": {"word": "rain"}}
    many = {"uses": [use] * 5}
    assert ask(StrictModel({"reply": many})) == many
    for wrong in ({"uses": [use | {"input": {}}]}, {"uses": [use | {"a": 1}]}):
        with pytest.raises(ReplyError, match="breaks the schema"):
            ask(StrictModel({"reply": wrong}))


def test_a_question_without_a_filter_gets_its_plan(full_forms):
    """The form leaves out the empty roles, and the reader still has them."""
    for said in ({}, {"roles": {}}):
        reply = {"topic": "rain", "kind": "new_search", **said}
        model = StrictModel({"reply": reply})
        read = KINDS["first plan"](model)
        assert (read.kind, read.topic) == ("new_search", "rain")
        assert read.roles == {}
    [(_, body)] = model.requests
    form = body["response_format"]["json_schema"]["schema"]
    for choice in form["properties"]["reply"]["anyOf"]:
        assert choice["required"] == ["topic", "kind"]


def test_a_tool_without_fields_gets_its_call(full_forms):
    uses = [{"tool": "hanging"}, {"tool": "echo", "input": {"word": "rain"}}]
    model = StrictModel({"reply": {"uses": uses}})
    reply = AGENTS["agent with 4 uses"](model)
    assert reply == {"uses": [uses[0] | {"input": {}}, uses[1]]}


@pytest.mark.parametrize("kind", [*CHECK_PARTS, *AGENTS])
def test_a_text_that_the_client_cuts_is_never_used(kind, full_forms):
    """Its start can look like a whole reply."""
    good = StrictModel()
    (KINDS | AGENTS)[kind](good)
    form = good.requests[0][1]["response_format"]["json_schema"]["schema"]
    text = json.dumps(fitting(form))
    if "reply" in form["properties"]:
        text = json.dumps(fitting(form)["reply"])
    cut = StrictModel(text.ljust(MAX_VISIBLE_CHARS) + "x")
    if kind == "summary":
        assert KINDS[kind](cut) == []
        return
    with pytest.raises(ReplyError, match="is cut off"):
        (KINDS | AGENTS)[kind](cut)


def test_each_task_for_a_model_has_a_kind(full_forms):
    tasks = {"conversation_overview"}  # The kind "summary" asks directly.
    dispatched = ConversationBackend.dispatch

    def noted(backend, operation, payload):
        tasks.add(operation)
        return dispatched(backend, operation, payload)

    with patch.object(ConversationBackend, "dispatch", noted):
        for kind in (KINDS | AGENTS).values():
            kind(StrictModel())
    assert tasks == {*get_args(ModelStage), "scope"}


def test_the_largest_forms_are_far_from_most_limits(full_forms):
    """A plan has no names of publishers, only what each one is for."""
    sizes = {}
    for kind in ("largest plan", "agent with 4 uses"):
        model = StrictModel()
        (KINDS | AGENTS)[kind](model)
        [(_, body)] = model.requests
        sizes[kind] = size(body["response_format"]["json_schema"]["schema"])
    levels, fields, values = sizes["largest plan"]
    assert levels == 2
    assert fields < 50  # 17 in December 2026, and Azure takes 100
    assert values < 500  # 89 in December 2026, and OpenAI takes 1,000
    assert sizes["agent with 4 uses"][0] == MAX_LEVELS


TEXT, NOTHING_SAID = {"type": "string"}, {"type": "null"}


@pytest.mark.parametrize(
    ("written", "sent"),
    [
        ({"type": "string", "const": "CSV"}, TEXT | {"enum": ["CSV"]}),
        ({"oneOf": [TEXT, NOTHING_SAID]}, {"anyOf": [TEXT, NOTHING_SAID]}),
        (
            {
                "type": "object",
                "properties": {},
                "anyOf": [TEXT, NOTHING_SAID],
            },
            {"anyOf": [TEXT, NOTHING_SAID]},
        ),
        (
            {"$ref": "#/$defs/Name", "description": "Who"},
            TEXT | {"description": "Who\nLimits: maxLength 9"},
        ),
        (
            {"type": "integer", "minimum": 2, "maximum": 4},
            {"type": "integer", "enum": [2, 3, 4]},
        ),
        (
            {"type": "integer", "minimum": 1},
            {"type": "integer", "description": "Limits: minimum 1"},
        ),
        *(
            (
                {"type": kind, "minimum": 0, "maximum": most},
                {
                    "type": kind,
                    "description": f"Limits: minimum 0, maximum {most}",
                },
            )
            for kind, most in (
                ("integer", 100),
                ("integer", 2**63),
                ("integer", 1e6),
                ("integer", 5.0),
                ("number", 4),
            )
        ),
    ],
)
def test_a_tool_of_an_operator_can_use_other_words(written, sent):
    """Pydantic writes the form of such a tool."""
    form = {
        "type": "object",
        "properties": {"field": written},
        "$defs": {"Name": TEXT | {"maxLength": 9}},
    }
    asked = {"model": "test", "messages": [], "format": form}
    body = json.loads(SERVICE.request(asked).body)
    schema = body["response_format"]["json_schema"]["schema"]
    assert schema["properties"] == {"field": sent}
    assert faults(schema) == []


EMPTY = {"type": "object", "properties": {}}
OUTER = closed_object({"inner": EMPTY})


@pytest.mark.parametrize(
    ("written", "sent", "read"),
    [
        (EMPTY, None, {}),
        # Pydantic writes this for a field with any names.
        ({"type": "object", "additionalProperties": True}, None, {}),
        ({"$ref": "#/$defs/Empty"}, None, {}),
        (OUTER, None, {"inner": {}}),
        ({"type": "array", "items": OUTER}, None, []),
        (
            {
                "anyOf": [
                    {"type": "array", "items": EMPTY},
                    {"type": "array", "items": OUTER},
                ]
            },
            None,
            [],
        ),
        ({"anyOf": [OUTER, NOTHING_SAID]}, {"anyOf": [NOTHING_SAID]}, None),
        ({"anyOf": [EMPTY, EMPTY]}, None, {}),
    ],
)
def test_a_field_with_nothing_to_say_is_only_read(written, sent, read):
    schema = closed_object({"word": TEXT, "field": written})
    schema["$defs"] = {"Empty": EMPTY}
    form = service_form(schema)
    assert form["properties"] == {
        "word": TEXT,
        **({"field": sent} if sent else {}),
    }
    assert faults(form) == []
    reply = {"word": "雨"} | ({"field": None} if sent else {})
    text = with_empty_fields(json.dumps(reply), schema)
    assert json.loads(text) == {"word": "雨", "field": read}
    assert done_reason(text, schema) == "stop"


def test_the_reply_as_it_came_must_fit(full_forms):
    """Its spaces are gone when the empty fields are back."""
    follow_up = plan("rain", RAIN)
    good = StrictModel()
    assert follow_up(good).roles == {}
    form = good.requests[0][1]["response_format"]["json_schema"]["schema"]
    assert "reply" not in form["properties"]
    text = json.dumps(fitting(form))
    follow_up(StrictModel(text.ljust(MAX_VISIBLE_CHARS)))
    with pytest.raises(ValueError, match="planner_incomplete"):
        follow_up(StrictModel(text.ljust(MAX_VISIBLE_CHARS + 1)))


@pytest.mark.parametrize("text", ["", "{", '{"word": 1}', "[]", "7"])
def test_a_reply_of_another_shape_stays_as_it_is(text):
    schema = {"anyOf": [closed_object({"word": TEXT, "field": EMPTY}), TEXT]}
    assert with_empty_fields(text, schema) == text


def test_our_own_model_still_gets_the_whole_form():
    model = OurModel(json.dumps(PLAN | {"topic": "rain"}))
    plan("rain")(model)
    [(_, body)] = model.requests
    asked = planning.planner_request("rain", FIRST, (), {})
    assert json.loads(body)["format"] == asked.reply_schema
    roles = [c["properties"]["roles"] for c in asked.reply_schema["anyOf"]]
    assert roles == [closed_object({})] * 2

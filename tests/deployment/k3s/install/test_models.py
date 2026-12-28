"""Ask a stand-in for a model service the question of the installation."""

import json
import re

import pytest

from depositarai.api import check_model_service
from depositarai.api.shared import model_service
from depositarai.operations.deployment.install import models
from depositarai.transport.http import (
    HTTPRequest,
    HTTPResponse,
    UrllibTransport,
)
from tests.api.shared.test_model_service import (
    MODEL,
    SECRET,
    Answer,
    completion,
    refusal,
)

GOOD = completion('{"reply":{"kind":"new_search","topic":"rain","roles":{}}}')
COLOUR = completion('{"colour": "green"}')
OFF = {"api": "ollama", "address": "", "model": "", "effort": ""}


class Pod:
    """Do here what the Pod of the installation does in the cluster."""

    def ask(self, role, service):
        return check_model_service.fault(role, service, UrllibTransport())


class Service:
    """Stand in for the HTTP boundary without opening a socket."""

    address = "https://models.example"

    def __init__(self):
        self.requests = []
        self.answers = []

    def send(self, request: HTTPRequest, **limits):
        self.requests.append(
            (
                request.url.removeprefix(self.address),
                dict(request.headers),
                json.loads(request.body),
            )
        )
        answer = self.answers.pop(0)
        if isinstance(answer, OSError):
            raise answer
        headers = tuple(
            (key.replace("_", "-"), value)
            for key, value in answer.headers.items()
        )
        return HTTPResponse(answer.status, headers, answer.body, request.url)


@pytest.fixture
def service(monkeypatch):
    fake = Service()
    monkeypatch.setattr(model_service, "_pauses", {})

    def send(_, request, **limits):
        return fake.send(request, **limits)

    monkeypatch.setattr(UrllibTransport, "send", send)
    return fake


def role(service, **settings):
    """Return the settings of a role, as the values of the chart have them."""
    given = {"api": "openai", "address": f"{service.address}/v1/"}
    given |= {"model": MODEL, "effort": "low", "keySecret": "model-key"}
    return given | settings


def check(service, *answers, keys=None, **roles):
    service.answers.extend(answers)
    roles = roles or {"answer": role(service), "scope": OFF}
    models.check(roles, keys or {"model-key": SECRET}, Pod())


def test_a_truncated_reply_with_valid_json_fails_preflight(monkeypatch):
    reply = completion(
        '{"reply":{"kind":"clarify","topic":null,"roles":{}}}',
        finish_reason="length",
    )
    monkeypatch.setattr(UrllibTransport, "send", lambda *a, **kw: reply)
    answer = {
        "api": "openai",
        "address": "https://models.example/v1",
        "model": MODEL,
    }
    with pytest.raises(ValueError, match="incomplete"):
        models.check({"answer": answer}, {}, Pod())


def test_a_good_service_gets_one_question(service, capsys):
    check(service, GOOD)
    [(path, headers, body)] = service.requests
    assert path == "/v1/chat/completions"
    assert headers["Authorization"] == f"Bearer {SECRET}"
    assert (body["model"], body["reasoning_effort"]) == (MODEL, "low")
    assert body["response_format"]["json_schema"]["strict"]
    assert "kind" in str(body["response_format"])
    assert "colour" not in str(body["response_format"])
    assert capsys.readouterr().out.splitlines() == [
        "Each question of a visitor will go to models.example.",
        "Asking the model of answer a question.",
    ]


@pytest.mark.parametrize(
    ("answer", "fault"),
    [
        (refusal(400), "refused the model or the form of the request"),
        (
            Answer(404, b'{"error":{"code":"model_not_found"}}'),
            "has no such model",
        ),
        (refusal(401), "refused the key (HTTP 401)"),
        (refusal(404), "has no such address or model"),
        (refusal(429, Retry_After="7"), "no quota left (HTTP 429) and says"),
        (
            completion('{"kind":"new_search","topic":"rain","roles":{}}'),
            "doesn't reply in the OpenAI format",
        ),
        (completion("Green."), "doesn't reply in the OpenAI format"),
        (completion('{"reply":{"colour":"blue"}}'), "JSON schema"),
        (completion('["colour"]'), "doesn't reply in the OpenAI format"),
        (completion(None), "doesn't reply in the OpenAI format"),
        (completion("{}", choices=2), "doesn't reply in the OpenAI format"),
    ],
)
def test_the_message_says_what_is_wrong(service, answer, fault):
    with pytest.raises(ValueError, match=re.escape(fault)) as stopped:
        check(service, answer)
    assert str(stopped.value).startswith("the test of models.answer failed: ")
    assert SECRET not in str(stopped.value)


def test_a_service_that_is_away_or_silent(service):
    with pytest.raises(ValueError, match="can't reach the service"):
        check(service, OSError(SECRET))
    with pytest.raises(ValueError, match="didn't answer in time"):
        check(service, TimeoutError(SECRET), scope=role(service))


def test_each_service_is_asked_once(monkeypatch):
    asked = []

    def reply(_, request, **options):
        asked.append(json.loads(request.body)["model"])
        return GOOD if asked[-1] == MODEL else COLOUR

    monkeypatch.setattr(UrllibTransport, "send", reply)
    answer = {
        "api": "openai",
        "address": "https://models.example/v1",
        "model": MODEL,
    }
    small = {**answer, "model": "small"}
    roles = {"answer": answer, "scope": small, "summary": answer}
    models.check(roles, {}, Pod())
    assert asked == [MODEL, "small"]


@pytest.mark.parametrize("host", ["llm.models.svc", "a.b.svc.cluster.local"])
def test_a_service_in_the_cluster_is_asked(monkeypatch, host):
    requests = []

    def reply(_, request, **options):
        requests.append(request)
        return GOOD

    monkeypatch.setattr(UrllibTransport, "send", reply)
    address = f"http://{host}:8080/v1"
    inside = {"api": "openai", "address": address, "model": MODEL}
    models.check({"answer": inside}, {}, Pod())
    [request] = requests
    assert request.url == address + "/chat/completions"
    assert "Authorization" not in dict(request.headers)


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        ('{"reply":{"colour":"green"}}', "JSON schema"),
        ('{"reply":{"kind":"clarify","topic":null,"roles":{}}}', "usable"),
        ('{"reply":{"kind":"new_search","topic":"  ","roles":{}}}', "usable"),
        ('{"reply":{"kind":"new_search","topic":"rain","roles":{}}}', ""),
        ('{"reply":{"kind":"new_search","topic":"fog","roles":{}}}', "usable"),
    ],
)
def test_the_answer_must_plan_a_search(monkeypatch, content, reason):
    from depositarai.api.conversation.turn.ask import planner_request
    from depositarai.api.conversation.wire.types import SearchState
    from depositarai.api.shared.model_service import ModelService

    questions = []

    def answer(_, request, **limits):
        questions.append(json.loads(request.body))
        return completion(content)

    monkeypatch.setattr(UrllibTransport, "send", answer)
    service = ModelService("https://models.example/v1", MODEL)
    found = Pod().ask("answer", service)
    assert reason in found if reason else not found
    [question] = questions
    query = json.loads(question["messages"][-1]["content"])["message"]
    expected = planner_request(query, SearchState(), (), {}).reply_schema
    schema = question["response_format"]["json_schema"]["schema"]
    assert schema["properties"]["reply"] == expected


def test_the_hosted_installation_stand_in_can_plan(monkeypatch):
    from tests.deployment.k3s.install.stand_ins import KEY, Models

    stand_in = Models()

    def answer(_, request, **limits):
        stand_in.requests.append((request.url, dict(request.headers)))
        reply = stand_in.reply_to(json.loads(request.body))
        return HTTPResponse(reply.status, (), reply.body, request.url)

    monkeypatch.setattr(UrllibTransport, "send", answer)
    role = {
        "api": "openai",
        "address": "https://models.example/v1",
        "model": MODEL,
        "keySecret": "model-key",
    }
    models.check({"answer": role}, {"model-key": KEY}, Pod())
    assert len(stand_in.requests) == 1

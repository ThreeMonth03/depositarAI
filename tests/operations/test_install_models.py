"""Ask a stand-in for a model service the question of the installation."""

import json
import re

import pytest

from depositarai.operations.deployment.install import models
from tests.api.shared.test_model_service import (
    MODEL,
    SECRET,
    Service,
    completion,
    refusal,
)

GOOD = completion('{"colour": "green"}')
OFF = {"api": "ollama", "address": "", "model": "", "effort": ""}


@pytest.fixture
def service(request):
    request.addCleanup = request.addfinalizer
    return Service(request)


def role(service, **settings):
    """Return the settings of a role, as the values of the chart have them."""
    given = {"api": "openai", "address": f"{service.address}/v1/"}
    given |= {"model": MODEL, "effort": "low", "keySecret": "model-key"}
    return given | settings


def check(service, *answers, keys=None, **roles):
    service.answers.extend(answers)
    roles = roles or {"answer": role(service), "scope": OFF}
    models.check(roles, keys or {"model-key": SECRET})


def test_a_truncated_reply_with_valid_json_fails_preflight(monkeypatch):
    reply = completion('{"colour": "green"}', finish_reason="length")
    monkeypatch.setattr(models.UrllibTransport, "send", lambda *a, **kw: reply)
    answer = {
        "api": "openai",
        "address": "https://models.example/v1",
        "model": MODEL,
    }
    with pytest.raises(ValueError, match="incomplete"):
        models.check({"answer": answer}, {})


def test_a_good_service_gets_one_question(service, capsys):
    check(service, GOOD)
    [(path, headers, body)] = service.requests
    assert path == "/v1/chat/completions"
    assert headers["Authorization"] == f"Bearer {SECRET}"
    assert (body["model"], body["reasoning_effort"]) == (MODEL, "low")
    assert body["response_format"]["json_schema"]["strict"]
    # A service that ignores the schema can't guess the form of the reply.
    assert "JSON" not in str(body["messages"])
    assert "colour" in str(body["response_format"])
    assert capsys.readouterr().out.splitlines() == [
        "Each question of a visitor will go to 127.0.0.1.",
        "Asking the model of answer a question.",
    ]


def test_a_site_without_the_reranker_says_what_it_lacks(service, capsys):
    off = {"enabled": False}
    check(service, answer={"api": "ollama"}, scope=OFF, reranker=off)
    assert "no AI summary" in capsys.readouterr().out
    on = {"enabled": True}
    check(service, answer={"api": "ollama"}, scope=OFF, reranker=on)
    assert not capsys.readouterr().out


@pytest.mark.parametrize(
    ("answer", "fault"),
    [
        (refusal(400), "refused the model or the form of the request"),
        (refusal(401), "refused the key (HTTP 401)"),
        (refusal(404), "has no such address or model"),
        (refusal(429, Retry_After="7"), "no quota left (HTTP 429) and says"),
        (completion("Green."), "the reply doesn't follow the JSON schema"),
        (completion('{"colour": "blue"}'), "doesn't follow the JSON schema"),
        (completion('["colour"]'), "doesn't follow the JSON schema"),
        (completion(None), "doesn't follow the JSON schema"),
        (completion("{}", choices=2), "doesn't reply in the OpenAI format"),
    ],
)
def test_the_message_says_what_is_wrong(service, answer, fault):
    with pytest.raises(ValueError, match=re.escape(fault)) as stopped:
        check(service, answer)
    assert str(stopped.value).startswith("the test of models.answer failed: ")
    assert SECRET not in str(stopped.value)


def test_a_service_that_is_away_or_silent(service, monkeypatch):
    # Nobody listens at the port 9.
    away = role(service, address="http://127.0.0.1:9/v1")
    with pytest.raises(ValueError, match="can't reach the service"):
        check(service, answer=away)
    monkeypatch.setattr(models, "SECONDS", 0.2)
    with pytest.raises(ValueError, match=r"didn't answer in 0\.2 seconds"):
        check(service, None)


def test_each_service_is_asked_once(monkeypatch):
    asked = []

    def reply(_, request, **options):
        asked.append(json.loads(request.body)["model"])
        return GOOD

    monkeypatch.setattr(models.UrllibTransport, "send", reply)
    answer = {
        "api": "openai",
        "address": "https://models.example/v1",
        "model": MODEL,
    }
    small = {**answer, "model": "small"}
    models.check({"answer": answer, "scope": small, "summary": answer}, {})
    assert asked == [MODEL, "small"]


@pytest.mark.parametrize("host", ["llm.models.svc", "a.b.svc.cluster.local"])
def test_a_service_in_the_cluster_is_not_asked(service, host):
    inside = role(service, address=f"http://{host}:8080/v1")
    check(service, answer=inside, scope=OFF)
    # A service at such an address can work without a key.
    check(service, GOOD, answer=role(service, keySecret=""))
    [(_, headers, _)] = service.requests
    assert "Authorization" not in headers

"""Synthetic replies exercise both trials through the real request bytes."""

import json
from itertools import cycle

import pytest

from depositarai.api.shared import model_service, model_slots, model_transport
from depositarai.model_policy import ANSWER_MODEL, ANSWER_MODEL_DIGEST
from depositarai.ollama import OPTIONS
from depositarai.operations.evaluation import paired
from depositarai.transport.http import HTTPResponse
from tests.operations.evaluation.test_planner_trials import (
    answers,
    model_reply,
)

LOST = object()


class Model:
    def __init__(self, replies):
        self.replies = iter(replies)
        self.bodies = []

    def send(self, request, **limits):
        if request.method == "GET":
            value = {
                "models": [
                    {"name": ANSWER_MODEL, "digest": ANSWER_MODEL_DIGEST}
                ]
            }
        else:
            body = json.loads(request.body)
            self.bodies.append(body)
            reply = next(self.replies)
            if reply is LOST:
                return HTTPResponse(503, (), b"", request.url)
            value = {
                "done": True,
                "done_reason": "length" if reply is None else "stop",
                "message": {
                    "content": model_reply(reply, body["format"])
                    if "kind" in (reply or {})
                    else json.dumps(reply)
                },
            }
        return HTTPResponse(200, (), json.dumps(value).encode(), request.url)


def run(monkeypatch, capsys, trial, replies):
    model = Model(replies)
    monkeypatch.setenv("SEARCH_API_ANSWER_ADDRESS", "http://127.0.0.1:11434")
    monkeypatch.setattr(model_transport, "UrllibTransport", lambda: model)
    monkeypatch.setattr(model_slots, "UrllibTransport", lambda **kw: model)
    paired.main([trial])
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    return rows, model.bodies


def test_medium_changes_only_effort_and_counts_the_cut_before_a_retry(
    monkeypatch, capsys
):
    good = list(answers())
    replies = [good[2], None, good[0], good[1], good[2]]
    for reply in good[2:]:
        replies.extend([reply, reply])
    rows, sent = run(monkeypatch, capsys, "planner", replies)
    assert len(rows) == 108
    first, second = rows[:2]
    assert first["gains"] == ["topic"]
    assert second["losses"] == ["topic"]
    assert first["medium"]["unfinished"] == 1
    assert len(first["medium"]["times"]) == 2
    assert first["medium"]["total_ms"] == sum(first["medium"]["times"])
    low, medium, retry = sent[:3]
    assert low["think"] == "low"
    assert medium == {**low, "think": "medium"}
    assert retry["think"] == "medium"
    assert all(body["options"] == OPTIONS for body in sent)


def test_match_first_changes_only_properties_and_scores_discarded_text(
    monkeypatch, capsys
):
    def answer(match, text):
        return {"datasets": [{"source": 2, "match": match, "contains": text}]}

    bad = answer("yes", "PRIVATE https://example.org")
    good = answer("partly", "記錄海水溫度")
    rows, sent = run(
        monkeypatch, capsys, "overview", cycle([bad, good, good, bad])
    )
    assert len(rows) >= 2
    assert "wrong_yes:2" in rows[0]["gains"]
    assert "discarded:2" in rows[0]["gains"]
    assert "wrong_yes:2" in rows[1]["losses"]
    assert "PRIVATE" not in json.dumps(rows)
    for baseline, variant in zip(sent[::2], sent[1::2], strict=True):
        path = baseline["format"]["properties"]["datasets"]["items"]
        other = variant["format"]["properties"]["datasets"]["items"]
        assert list(path["properties"]) == ["source", "contains", "match"]
        assert list(other["properties"]) == ["source", "match", "contains"]
        assert baseline == variant
        assert baseline["think"] == "low"


def test_a_cut_summary_cannot_earn_a_gain_by_dropping_everything(
    monkeypatch, capsys
):
    rows, _ = run(monkeypatch, capsys, "overview", cycle([None, None]))
    assert all(row["baseline"]["unfinished"] == 1 for row in rows)
    assert all(not row["gains"] and not row["losses"] for row in rows)


def test_a_lost_reply_gives_no_gain_and_stays_a_loss(monkeypatch, capsys):
    good = list(answers())
    planner = [LOST, good[0], good[2], LOST]
    for reply in good[2:]:
        planner.extend([reply, reply])
    draft = {"source": 2, "match": "yes", "contains": "記錄海水溫度"}
    summary = {"datasets": [draft]}
    for trial, replies in (
        ("planner", planner),
        ("overview", [LOST, summary, summary, LOST, *[summary] * 4]),
    ):
        rows, _ = run(monkeypatch, capsys, trial, replies)
        name = "medium" if trial == "planner" else "match_first"
        assert "failed" in rows[0]["baseline"]["failures"]
        assert rows[1]["baseline"]["failures"]
        assert "failed" in rows[1][name]["failures"]
        assert not rows[0]["gains"] and not rows[1]["gains"]
        assert "failed" in rows[1]["losses"]


def test_only_the_first_draft_of_a_source_counts(monkeypatch, capsys):
    first = {"source": 1, "match": "no", "contains": "記錄海水溫度"}
    reply = {"datasets": [first, {**first, "match": "yes"}]}
    rows, _ = run(monkeypatch, capsys, "overview", cycle([reply]))
    side = rows[0]["baseline"]
    assert side["verdicts"] == {"1": "no"}
    assert side["failures"] == ["missing_yes:1", "discarded:1"]


def test_trials_require_a_pinned_model(monkeypatch):
    monkeypatch.setenv("SEARCH_API_ANSWER_API", "openai")
    monkeypatch.setattr(model_service, "read_key", lambda name: "test")
    monkeypatch.setenv("SEARCH_API_ANSWER_MODEL", "example")
    monkeypatch.setenv("SEARCH_API_ANSWER_ADDRESS", "https://example.org")
    with pytest.raises(SystemExit):
        paired.main(["planner"])

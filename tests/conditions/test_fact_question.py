"""The model gets the same requests as in the test that it passed."""

import json
from pathlib import Path

import pytest

from depositarai.api.shared.model_service import ModelService
from depositarai.api.shared.model_transport import ModelTransport
from depositarai.conditions import fact_question
from depositarai.conditions.found_facts import Question
from depositarai.ollama import AnswerModelClient
from depositarai.operations.deployment.refresh import find_facts
from depositarai.transport.http import HTTPResponse

# The program of the test wrote these requests, for an invented record.
RECORDED = json.loads(Path("tests/fixtures/found-facts.json").read_bytes())
SHOWN = RECORDED["found"]["time"]


def _record():
    """Keep column names apart, because nobody may quote them."""
    files = [
        {**file, "read_text": "", "columns": file["read_text"]}
        if file["format"] == "CSV"
        else {**file, "columns": ""}
        for file in RECORDED["record"]["files"]
    ]
    return {**RECORDED["record"], "files": files}


def _answer(*replies, items=RECORDED["items"], record=None):
    """Return the result of the question, and what the model got."""
    sent = []

    def ask(*request):
        sent.append(request)
        return replies[len(sent) - 1]

    question = Question(tuple(items), record or _record())
    return question.answer(ask), sent


def test_the_requests_are_those_of_the_measurement(monkeypatch):
    sent = []
    models = [{"name": fact_question.MODEL, "digest": fact_question.MODEL_SHA}]

    class Wire:
        def send(self, request, *, timeout, max_bytes):
            value = {"models": models}
            if request.url.endswith("/api/ps"):
                sizes = ("size", "size_vram", "context_length")
                value = {"models": [{**models[0], **dict.fromkeys(sizes, 9)}]}
            elif request.method == "POST":
                sent.append(request.body)
                reply = json.dumps(RECORDED["replies"][len(sent) - 1])
                value = {
                    "done": True,
                    "done_reason": "stop",
                    "message": {"content": reply},
                }
            body = json.dumps(value).encode()
            return HTTPResponse(200, (), body, request.url)

    monkeypatch.setattr(find_facts, "GAP_SECONDS", 0)
    service = ModelService("http://ollama.test:11434")
    ollama = ModelTransport(
        "answer", keep_alive=-1, service=service, transport=Wire()
    )
    client = AnswerModelClient(
        ollama, fact_question.MODEL, fact_question.MODEL_SHA
    )
    question = Question(tuple(RECORDED["items"]), _record())
    found = question.answer(
        lambda *request: find_facts.ask(
            client, *request, max_tokens=fact_question.MAX_TOKENS
        )
    )
    assert found == RECORDED["found"]
    expected = []
    for request in RECORDED["requests"]:
        # This limit is the only difference. No reply in the test was as long.
        assert request["options"]["num_predict"] == 2048
        options = {**request["options"], "num_predict": 1024}
        request = {**request, "options": options}
        text = json.dumps(request, ensure_ascii=False, separators=(",", ":"))
        expected.append(text.encode())
    assert sent == expected


def _found(quote, *, item="time", **changes):
    """Return the passage that the model checks for this quote."""
    reply = {item: {"quote": quote, "value": "", "states": "yes"}}
    good = {item: {"about": "data", "states": "yes"}}
    record = {**_record(), **changes}
    found, sent = _answer(reply, good, items=[item], record=record)
    if found:
        assert sent[1][2] == {"title": record["title"], "passages": found}
    return found.get(item)


LONG = (
    "The club has members in ten villages, and it meets each month. "
    "Volunteers counted the hedges in May 2021. "
    "Ask Mr Reed, Tel 02-1234-5678, or the office in the main street."
)


@pytest.mark.parametrize(
    ("quote", "changes", "passage"),
    [
        ("May 2021", {}, SHOWN),
        (
            "May 2021",
            {"notes": LONG},
            "Volunteers counted the hedges in May 2021.",
        ),
        ("the club", {"notes": LONG}, LONG[:62]),
        ("hedge report", {"notes": ""}, "Hedge report"),
        ("ask Mr Reed", {"notes": LONG}, "Ask Mr Reed"),
        (
            "in the main street",
            {"notes": LONG + LONG[63:]},
            "in the main street",
        ),
        (
            "樹籬的高度",
            {"notes": "春天時" + "很長" * 80 + "。志工量了樹籬的高度。很好。"},
            "志工量了樹籬的高度。",
        ),
        ("in long", {"notes": "in long " * 40}, "in long"),
        (
            "Taiwan",
            {"title": "Taiwanese birds", "notes": "Counted in Taiwan."},
            "Counted in Taiwan.",
        ),
        (
            "Taiwan",
            {"notes": "Taiwanese birds. Counted in Taiwan. " + "x" * 150},
            "Counted in Taiwan.",
        ),
        (
            "at the café",
            {"notes": "Seen at the caféa@example.org"},
            "at the café",
        ),
        (
            "Counted in Taiwan.",
            {"notes": "Counted in Taiwan. Later abroad. " + "x" * 150},
            "Counted in Taiwan.",
        ),
    ],
    ids=[
        "a short text",
        "a sentence",
        "the first sentence",
        "the text of a file",
        "a contact beside it",
        "a contact in the sentence",
        "Chinese",
        "a long sentence",
        "a part of a word in the title",
        "a part of a word in another sentence",
        "a contact without a space",
        "a quote that ends its sentence",
    ],
)
def test_a_passage_can_be_understood_alone(quote, changes, passage):
    assert _found(quote, **changes) == passage


@pytest.mark.parametrize(
    "title",
    [
        "2021/05/01 - 2021/05/31",
        "民國110年5月至6月",
        "2020–2021",
        "2020年。",
    ],
)
def test_a_date_alone_says_nothing(title):
    assert _found(title, title=title) is None
    assert _found(title, title=title, item="place") == title
    # An older version of this program can have saved it.
    asked = Question(("time",), {**_record(), "title": title})
    assert asked.accepted({"time": title}) == {}


def test_a_column_name_is_sent_but_never_quoted():
    found, [request] = _answer(
        {"time": {"quote": "hedge height date", "states": "yes"}},
        items=["time"],
    )
    assert found == {}
    assert request[2]["files"][0]["read_text"] == "hedge height date"


@pytest.mark.parametrize(
    "verdict",
    [
        {"about": "data", "states": "no"},
        {"about": "works", "states": "yes"},
        {"about": "data"},
        None,
    ],
)
def test_the_second_look_can_refuse(verdict):
    checked = {"time": verdict} if verdict else {}
    reply = {"time": {"quote": "May 2021", "states": "yes"}}
    assert _answer(reply, checked, items=["time"])[0] == {}


def test_without_a_passage_there_is_no_second_question():
    for reply in (
        {},
        {"time": {"quote": "", "states": "yes"}},
        {"time": {"quote": "May 2021", "states": "no"}},
        {"time": {"quote": "June 2021", "states": "yes"}},
        {"place": {"quote": "Blue Creek", "states": "yes"}},
    ):
        found, sent = _answer(reply, items=["time"])
        assert found == {}
        assert len(sent) == 1

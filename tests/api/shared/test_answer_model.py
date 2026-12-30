import traceback

import pytest

from depositarai.api.shared.answer_model import ReplyError, ask
from depositarai.api.shared.json_schema import OUTSIDE_SCHEMA, OVER_LIMITS
from depositarai.api.shared.model_replies import _reply_outcome
from tests.support.answer_model import answering

TASK = "conversation_translate"


def test_only_an_empty_stop_means_the_model_has_no_text():
    reply = {"status": "incomplete", "done_reason": "stop"}
    assert _reply_outcome({**reply, "visible_output": "  "}, {}) == "empty"
    assert _reply_outcome({**reply, "visible_output": "rain"}, {}) is None
    reply.update(done_reason="content_filter", visible_output="")
    assert _reply_outcome(reply, {}) is None


def test_the_task_checks_the_fields_of_the_reply():
    with answering('{"unexpected": "海溫"}') as generate:
        reply = ask(TASK, "Rules", {"topic": "海溫"}, {}, max_tokens=5)
    assert reply == {"unexpected": "海溫"}
    generate.assert_called_once_with(
        "Rules", '{"topic": "海溫"}', {}, think="low", max_tokens=5
    )


@pytest.mark.parametrize(
    "output", [None, "", "PRIVATE", '{"PRIVATE": 1, "PRIVATE": 2}', "\ud800"]
)
def test_an_error_names_the_task_and_repeats_no_reply(output):
    with answering(output), pytest.raises(ReplyError, match=TASK) as failure:
        ask(TASK, "Rules", {}, {})
    assert "PRIVATE" not in "".join(traceback.format_exception(failure.value))


def test_an_error_of_the_connection_stays_as_it_is():
    with answering("{}") as generate:
        generate.side_effect = TimeoutError
        with pytest.raises(TimeoutError):
            ask(TASK, "Rules", {}, {})


def test_a_cut_reply_is_rejected_even_if_its_json_is_complete():
    with answering("{}") as generate:
        generate.return_value["status"] = "incomplete"
        with pytest.raises(ReplyError, match=f"{TASK}: the reply is cut"):
            ask(TASK, "Rules", {}, {})


@pytest.mark.parametrize("reason", [OUTSIDE_SCHEMA, OVER_LIMITS, "length"])
@pytest.mark.parametrize(
    ("checks", "taken"),
    [
        ({}, ()),
        ({"checks_limits": True}, (OVER_LIMITS,)),
        ({"checks_schema": True}, (OUTSIDE_SCHEMA, OVER_LIMITS)),
    ],
)
def test_only_a_caller_that_checks_a_wrong_reply_gets_it(
    reason, checks, taken
):
    with answering("{}", done_reason=reason) as generate:
        generate.return_value["status"] = "incomplete"
        if reason in taken:
            assert ask(TASK, "Rules", {}, {}, **checks) == {}
            return
        fault = "is cut off" if reason == "length" else "breaks the schema"
        with pytest.raises(ReplyError, match=f"{TASK}: .* {fault}"):
            ask(TASK, "Rules", {}, {}, **checks)

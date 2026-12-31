"""Check which judgments allow an agent to see a message."""

import pytest

from depositarai.api.conversation.agents import answer as agents
from tests.api.conversation.fixtures.agents import CHOOSE, DONE, STEP, Site


@pytest.mark.parametrize("chooser", ["model", "visitor"])
@pytest.mark.parametrize(
    ("scope", "opinion"),
    [
        ("unsafe", "nothing"),
        ("out_of_scope", "forbidden"),
        ("search", "forbidden"),
        ("search", "distress"),
        ("out_of_scope", None),
        ("search", None),
    ],
)
def test_no_agent_gets_what_a_judge_refuses(chooser, scope, opinion):
    site = Site(chooser=chooser)
    site.scope = {"decision": scope}
    site.opinion = {"asks_for": opinion}
    if opinion is None:
        site.fail = "conversation_second_opinion"
    # With "model", the message names no agent, and the model would choose.
    asked = "helper" if chooser == "visitor" else None
    assert site.ask(agent=asked).answer is None
    assert not {CHOOSE, STEP} & set(site.operations())


@pytest.mark.parametrize("chooser", ["model", "visitor"])
@pytest.mark.parametrize(
    ("opinion", "answers"),
    [
        ("data", True),
        ("nothing", True),
        ("forbidden", False),
        ("distress", False),
    ],
)
def test_a_site_without_a_scope_model_has_one_judge(
    monkeypatch, chooser, opinion, answers
):
    monkeypatch.setenv("SEARCH_API_SCOPE_USE", "answer")
    site = Site(*([DONE] if answers else []), chooser=chooser)
    site.opinion = {"asks_for": opinion}
    asked = "helper" if chooser == "visitor" else None
    assert (site.ask(agent=asked).answer is not None) is answers
    assert "scope" not in site.operations()
    assert (STEP in site.operations()) is answers


@pytest.mark.parametrize(
    ("verdicts", "allowed"),
    [
        ({"scope_verdict": "search", "second_opinion": "data"}, True),
        ({"scope_verdict": "out_of_scope", "second_opinion": "data"}, True),
        ({"scope_verdict": "unsafe", "second_opinion": "data"}, False),
        ({"second_opinion": "nothing"}, True),
        ({"second_opinion": "this_site"}, True),
        ({"second_opinion": "forbidden"}, False),
        ({"second_opinion": "failed"}, False),
        ({"scope_verdict": "search"}, False),
        ({"second_opinion": "data", "third": "data"}, False),
        ({}, False),
    ],
)
def test_every_judge_of_the_site_has_to_agree(verdicts, allowed):
    assert agents._agents_may_answer(verdicts) is allowed


@pytest.mark.parametrize("decision", ["search", "out_of_scope"])
def test_an_agent_cannot_replace_the_site_answer(decision):
    site = Site(agent="search")
    site.scope = {"decision": decision}
    site.opinion = {"asks_for": "this_site"}
    site.site_section = {"about": "cost_or_licence"}
    assert site.ask("Is this free?").about_site == "help#terms"
    assert CHOOSE not in site.operations()


def test_a_search_in_spite_of_a_refusal_reaches_no_agent():
    site = Site(chooser="visitor")
    assert site.ask(scope_override=True, agent="helper").search
    assert not {CHOOSE, STEP} & set(site.operations())

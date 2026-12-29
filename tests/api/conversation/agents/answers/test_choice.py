"""Check how a visitor or a model chooses an agent or a search."""

import pytest

from tests.api.conversation.fixtures.agents import (
    CHOOSE,
    DONE,
    SHOWN,
    STEP,
    Site,
)


@pytest.mark.parametrize(
    "fields",
    [
        {"scope_override": True},
        {"query": "只要 CSV", "state": SHOWN},
        {"agent": "search"},
        {"state": SHOWN, "record_question": "What does it contain?"},
    ],
)
def test_a_message_that_is_surely_a_search_asks_for_no_agent(fields):
    site = Site()
    assert site.ask(**fields).search
    assert CHOOSE not in site.operations()


@pytest.mark.parametrize(
    "choice", ["search", "unknown", ["helper"], TimeoutError()]
)
def test_without_a_choice_the_site_searches(choice):
    site = Site(agent=choice)
    assert site.ask().search
    assert CHOOSE in site.operations()
    assert STEP not in site.operations()


def test_if_the_model_chooses_nobody_names_an_agent():
    site = Site(agent="search")
    assert site.ask(agent="helper").search
    assert CHOOSE in site.operations()


def test_the_visitor_can_choose_and_then_no_model_does():
    site = Site(chooser="visitor")
    assert site.ask().search
    assert site.ask(agent="unknown").search
    site.replies.append(DONE)
    assert site.ask("只要 CSV", state=SHOWN, agent="helper").answer
    assert CHOOSE not in site.operations()

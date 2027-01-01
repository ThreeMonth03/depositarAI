"""Read the answer of the search API to whoever waits for it."""

import pytest

from depositarai.transport.version import (
    ABOUT_SITE_VERSION,
    CONVERSATION_CONTRACT_VERSION,
    PAGE_HELP_VERSION,
    SUPPORTED_CONTRACTS,
    TURN_LOCALE_VERSION,
    verify_ready,
)

READY = {"ready": True, "documents": 7}


def test_a_new_contract_keeps_the_current_reader():
    assert ABOUT_SITE_VERSION == 42
    assert PAGE_HELP_VERSION == 43
    assert SUPPORTED_CONTRACTS[-1] == CONVERSATION_CONTRACT_VERSION
    assert SUPPORTED_CONTRACTS[3:] == tuple(
        range(TURN_LOCALE_VERSION, CONVERSATION_CONTRACT_VERSION + 1)
    )


def test_a_search_works_with_and_without_a_reranker():
    verify_ready(READY | {"reranker_ready": True}, 7, reranker=True)
    verify_ready(READY, 7, reranker=False)


def test_a_reranker_that_is_on_says_so():
    with pytest.raises(ValueError, match="readiness"):
        verify_ready(READY, 7, reranker=True)
    with pytest.raises(ValueError, match="readiness"):
        verify_ready(READY | {"reranker_ready": True}, 7, reranker=False)


@pytest.mark.parametrize(
    "answer",
    [
        READY | {"documents": 8},
        READY | {"documents": 7.0},
        READY | {"ready": False},
        READY | {"reranker_ready": False},
        READY | {"reranker_ready": None},
        READY | {"other": 1},
        {"ready": True},
        [],
    ],
)
@pytest.mark.parametrize("reranker", [True, False])
def test_any_other_answer_means_not_ready(answer, reranker):
    with pytest.raises(ValueError, match="readiness"):
        verify_ready(answer, 7, reranker=reranker)

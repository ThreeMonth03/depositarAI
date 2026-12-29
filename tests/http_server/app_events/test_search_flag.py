"""Check when a turn counts as a search, even with no cards."""

from types import SimpleNamespace

import pytest

from depositarai.http_server.app_events import TurnEvent

from .fixtures import QUESTION, REQUEST_ID, SESSION_ID


class AppEventTests:
    __test__ = True

    @pytest.mark.parametrize(
        ("question", "status", "search"),
        [
            pytest.param(QUESTION, "ok", True, id="empty-list"),
            pytest.param(None, "ok", True, id="no-question"),
            pytest.param(QUESTION, "degraded", True, id="degraded-search"),
            pytest.param(QUESTION, "ok", False, id="answer-only"),
            pytest.param(QUESTION, "unavailable", False, id="unavailable"),
        ],
    )
    def test_search_flag_comes_from_the_reply_even_without_cards(
        self, question, status, search
    ):
        event = TurnEvent(REQUEST_ID, SESSION_ID, question)
        event.returned(
            SimpleNamespace(
                status=status,
                reason="none",
                plan=None,
                timing_ms={},
                log_without_question=False,
                warning_codes=[],
                search=SimpleNamespace(
                    applied_conditions=None, cards=[], relevant_count=None
                )
                if search
                else None,
            )
        )
        assert event.fields(False)["has_search"] is search
        event.status = "cancelled"
        assert not event.fields(False)["has_search"]

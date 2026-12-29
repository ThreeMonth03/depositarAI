"""Provide a session with a summary waiting to be sent."""

import unittest
from unittest.mock import AsyncMock, Mock

from depositarai.http_server.app_events import OverviewEvent
from depositarai.http_server.settings import configure
from depositarai.website_backend.overview import Overviews, UserOverview
from depositarai.website_backend.sessions import Session


class PendingOverviewFixture(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        configure()

    def pending(self, request, card_ids=None):
        return Session(
            0,
            version=1,
            overview=request,
            overview_version=1,
            previous_dataset_ids=tuple(request.dataset_ids)
            if card_ids is None
            else card_ids,
        )

    def summarize(
        self,
        session,
        upstream,
        line,
        event=None,
        *,
        trace=None,
        locale=None,
        **options,
    ):
        """Ask for the summary of the first turn as the website does."""
        options = {
            "latest": AsyncMock(return_value=session),
            "include_fields": False,
            "client": "a" * 64,
            "network": None,
            **options,
        }
        overviews = Overviews(upstream, line, trace or Mock(), Mock())
        payload = UserOverview(version=1, locale=locale)
        event = event or OverviewEvent("r", "s", 1)
        return overviews.queue(session, payload, event, **options)

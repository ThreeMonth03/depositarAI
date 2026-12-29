"""Provide a session with a summary waiting to be sent."""

import unittest

from depositarai.website_backend.sessions import Session


class PendingOverviewFixture(unittest.IsolatedAsyncioTestCase):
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

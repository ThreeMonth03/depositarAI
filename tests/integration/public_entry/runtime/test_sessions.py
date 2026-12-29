"""Check session ownership, withdrawals and refunds."""

from __future__ import annotations

import pytest

from tests.integration.public_entry import session_checks

pytestmark = pytest.mark.docker(job="entry-policy-runtime")


class PublicEntrySessionManagementTests(
    session_checks.PublicEntrySessionManagementTests
):
    """Check session management on the public entry."""

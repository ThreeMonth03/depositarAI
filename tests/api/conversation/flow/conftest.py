"""Load the previous site for route and diagram checks."""

import asyncio
import sys

import pytest

from tests.support.dataset_fixtures import in_memory
from tests.support.site_flow import site_engine

from .fixtures import SITE_FLOW


@pytest.fixture
def previous_site(monkeypatch):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    monkeypatch.delenv("SEARCH_API_SCOPE_USE", raising=False)
    monkeypatch.setattr(sys, "path", sys.path.copy())
    yield site_engine(
        SITE_FLOW.parent / "previous_site", monkeypatch=monkeypatch
    )
    for name in ("old_step", "old_agent", "old_tools"):
        sys.modules.pop(name, None)

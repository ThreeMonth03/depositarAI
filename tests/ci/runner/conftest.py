import os

import pytest


@pytest.fixture
def all_cpus(monkeypatch):
    cpus = set(range(os.cpu_count() or 1))
    monkeypatch.setattr(os, "sched_getaffinity", lambda _: cpus)

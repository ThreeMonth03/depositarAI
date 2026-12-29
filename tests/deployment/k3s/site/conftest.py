"""Give each test a site of its own."""

import subprocess

import pytest

from depositarai.operations.deployment import storage
from depositarai.operations.deployment.refresh import (
    status,
)
from depositarai.operations.deployment.release import units

from .stand_in_site import Site


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "check", lambda folder, **kw: "ok")
    monkeypatch.setattr(status, "STATUS_FILE", tmp_path / "last-run.json")
    monkeypatch.setenv("KUBECONFIG", "/example/config")
    monkeypatch.setenv("SITE_LEASE", "/example/lease")
    monkeypatch.delenv("REFRESH_ROOT", raising=False)
    fake = Site(tmp_path)
    monkeypatch.setattr(units, "user_unit_directory", lambda: fake.unit.parent)
    monkeypatch.setattr(subprocess, "run", fake.run)
    return fake

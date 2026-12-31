"""A failed connection of the installation says why, and what to check."""

import socket
import ssl
from unittest.mock import Mock
from urllib.error import URLError

import pytest

from depositarai.operations import image_registry, recipe_hash
from depositarai.operations.deployment.install import models, network
from tests.api.shared.test_model_service import MODEL, SECRET

from .test_models import Pod

# Why no connection came about, and a word of the advice for it
CONNECTIONS = [
    (socket.gaierror(-2, SECRET), "DNS server"),
    (ssl.SSLCertVerificationError(1, SECRET), "certificate"),
    (ConnectionRefusedError(111, SECRET), "port"),
    (TimeoutError(SECRET), "firewall"),
    (OSError(113, SECRET), "can't reach .* Check its network"),
]


@pytest.mark.parametrize(("error", "advice"), CONNECTIONS)
def test_a_failed_connection_names_its_cause(monkeypatch, error, advice):
    opened = Mock(side_effect=URLError(error))
    monkeypatch.setattr("urllib.request.OpenerDirector.open", opened)
    inside = {"api": "openai", "address": "http://a.b/v1", "model": MODEL}
    with pytest.raises(ValueError, match=advice) as stopped:
        models.check({"scope": inside}, {}, Pod())
    assert "models.scope.address" in str(stopped.value)
    assert "this machine" not in str(stopped.value)
    assert SECRET not in str(stopped.value)


@pytest.mark.parametrize(
    ("error", "advice"),
    [
        *((URLError(error), advice) for error, advice in CONNECTIONS),
        (TimeoutError(SECRET), "firewall"),
        (image_registry.RegistryError(403, SECRET), "with HTTP 403"),
        (FileNotFoundError(2, SECRET, "gh"), "gh attestation trusted-root"),
        (KeyError(SECRET), "the lookup at ghcr.io failed"),
    ],
)
def test_the_image_for_the_test_names_its_cause(monkeypatch, error, advice):
    monkeypatch.setattr(image_registry, "published", Mock(side_effect=error))
    recipes = {"conversation-api": "a" * 64}
    monkeypatch.setattr(recipe_hash, "published_recipes", lambda: recipes)
    with pytest.raises(ValueError, match=advice) as stopped:
        network._image()
    assert "Can't find the published" in str(stopped.value)
    assert SECRET not in str(stopped.value)

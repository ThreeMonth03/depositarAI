"""Provide local file records, search examples and simulated HTTP replies."""

import json
from email.message import Message
from io import BytesIO
from types import SimpleNamespace

from tests.support.catalog_export import SKILL
from tests.support.handbook import commands_under

PROGRAM = SKILL.with_name("catalog.py")
SITE = "https://example.test"
QUERY = json.loads(commands_under(SKILL, "CKAN catalog", "json"))


class Response(BytesIO):
    headers: Message


def serve(monkeypatch, catalog, receive):
    opener = SimpleNamespace(open=receive)
    monkeypatch.setattr(
        catalog["urllib"].request, "build_opener", lambda *_: opener
    )


def file(name, fmt="CSV"):
    return {"id": name, "name": name, "format": fmt, "url": SITE + "/" + name}

"""Check the summary graph and the worker's reply contract."""

import asyncio
import json
import shutil
import sys
from typing import ClassVar

import pytest
import yaml

from depositarai.api.conversation.agents.load import (
    DEFAULT,
    VARIABLE,
    extensions_from_environment,
)
from depositarai.api.conversation.conversation_backend import (
    ConversationBackend,
)
from depositarai.api.conversation.flow import Piece
from depositarai.api.conversation.overview import ask as overview
from depositarai.api.conversation.overview.ask import WriteDrafts
from depositarai.api.conversation.overview.reply import (
    OverviewEngine,
    SummaryReply,
)
from depositarai.api.conversation.wire.agent_settings import SettingsError
from depositarai.api.conversation.wire.public_replies import OverviewRequest
from depositarai.api.shared.backend import BackendFailure
from tests.api.conversation.fixtures.agents import SETTINGS
from tests.api.conversation.fixtures.overview import GenerateCase
from tests.support.dataset_fixtures import (
    IDS,
    ConversationFixture,
    ConversationHTTPFixture,
)

from .fixtures import SITE_FLOW


@pytest.mark.parametrize(
    ("index", "change", "error"),
    [
        (
            0,
            {
                "class": f"{WriteDrafts.__module__}.WriteDrafts",
                "next": {"incomplete": "end", "drafts": "check"},
            },
            "start with Input = OverviewRequest",
        ),
        (0, {"next": {"records": "end"}}, "SummaryRecords.*row 2"),
        (1, {"next": {"drafts": "check"}}, "missing.*incomplete"),
        (
            1,
            {"next": {"incomplete": "end", "drafts": "end"}},
            "SummaryDrafts.*row 3",
        ),
        (2, {"class": "missing.Check"}, "cannot import"),
    ],
)
def test_summary_errors_name_the_row_and_repair(
    tmp_path, monkeypatch, index, change, error
):
    file = tmp_path / "extensions.json"
    file.write_text("{}")
    monkeypatch.setenv(VARIABLE, str(file))
    plan = {"summary": yaml.safe_load(DEFAULT.read_bytes())["summary"]}
    row = plan["summary"][index]
    row.update(change)
    (tmp_path / "flow.yaml").write_text(yaml.safe_dump(plan))
    with pytest.raises(
        SettingsError,
        match=f"flow.yaml: summary: row {index + 1}: .*{error}",
    ):
        extensions_from_environment()


def test_duplicate_summary_key_names_its_row(tmp_path, monkeypatch):
    file = tmp_path / "extensions.json"
    file.write_text("{}")
    monkeypatch.setenv(VARIABLE, str(file))
    line = "drafts: check"
    (tmp_path / "flow.yaml").write_text(
        DEFAULT.read_text().replace(line, f"{line}, {line}")
    )
    with pytest.raises(
        SettingsError, match="flow.yaml: summary: row 2: line .*next"
    ):
        extensions_from_environment()


def test_the_api_uses_the_sites_writer_and_translator(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "path", sys.path.copy())
    file = tmp_path / "extensions.json"
    file.write_text("{}")
    monkeypatch.setenv(VARIABLE, str(file))
    shutil.copy(SITE_FLOW / "site_summary.py", tmp_path)
    plan = {"summary": yaml.safe_load(DEFAULT.read_bytes())["summary"]}
    plan["summary"][1:2] = [
        {
            "id": "write",
            "class": "site_summary.Writer",
            "next": {"written": "translate"},
        },
        {
            "id": "translate",
            "class": "site_summary.Translate",
            "next": {"translated": "check"},
        },
    ]
    (tmp_path / "flow.yaml").write_text(yaml.safe_dump(plan))
    case = GenerateCase()
    case.setUp()
    try:
        monkeypatch.setattr(
            overview.Settings,
            "from_environment",
            lambda: case.settings,
        )
        api = ConversationHTTPFixture(
            case, ConversationBackend(), eligibility_root=case.root
        )
        response = api.overview(query="找水質資料")
        assert response.status_code == 200
        assert "收錄水溫" in response.json()["sentences"][0]["text"]
    finally:
        case.doCleanups()
        sys.modules.pop("site_summary", None)


def test_worker_reports_broken_contract(caplog, monkeypatch):
    monkeypatch.setattr(
        overview.Settings, "from_environment", lambda: SETTINGS
    )

    class Broken(Piece):
        Input = OverviewRequest
        Output: ClassVar = {"reply": SummaryReply}

        async def run(self, turn, value):
            return "reply", {"private words": value}

    backend = ConversationBackend()
    step = extensions_from_environment().summary["collect"]
    backend.summary = {
        "broken": step._replace(piece=Broken(), targets={"reply": "end"})
    }
    request = OverviewRequest(
        query="氣候", dataset_ids=IDS[:1], catalog_manifest_sha256="b" * 64
    )
    with pytest.raises(BackendFailure, match="backend unavailable"):
        backend._exchange(
            "conversation_overview", request.model_dump_json().encode()
        )
    assert json.loads(caplog.messages[-1])["step"] == "broken"
    assert "reply requires SummaryReply" in caplog.text
    assert "private words" not in caplog.text


def test_overview_rejects_a_source_outside_the_request(monkeypatch):
    backend = ConversationFixture()
    backend.overview["sentences"][0]["sources"] = [1, 5]
    request = OverviewRequest(
        query="氣候", dataset_ids=IDS[:2], catalog_manifest_sha256="b" * 64
    )
    _check_rejected_overview(monkeypatch, backend, request)


@pytest.mark.parametrize(
    "fields",
    [
        {"status": "ok"},
        {"status": "none"},
        {"status": "ok", "sentences": []},
        {"status": "none", "sentences": [{"text": "水。", "sources": [1]}]},
    ],
)
def test_worker_rejects_missing_or_inconsistent_sentences(fields):
    with pytest.raises(ValueError, match="sentences"):
        SummaryReply.model_validate(fields)


def test_summary_step_cannot_add_an_invisible_field():
    fields = {"status": "none", "sentences": []}
    reply = SummaryReply.model_validate(fields)
    with pytest.raises(ValueError, match="notice"):
        SummaryReply.model_validate({**fields, "notice": "private words"})
    with pytest.raises(TypeError):
        reply["notice"] = "private words"


def test_overview_rejects_unknown_worker_fields(monkeypatch):
    backend = ConversationFixture()
    backend.overview["notice"] = "private words"
    request = OverviewRequest(
        query="氣候", dataset_ids=IDS[:1], catalog_manifest_sha256="b" * 64
    )
    _check_rejected_overview(monkeypatch, backend, request)


def _check_rejected_overview(monkeypatch, backend, request):
    monkeypatch.setattr(
        "depositarai.api.conversation.overview.reply.require_eligible",
        lambda *_: None,
    )
    reply = asyncio.run(
        OverviewEngine(SETTINGS, backend).overview(request, "test")
    )
    assert reply.status == "unavailable"
    assert not reply.sentences

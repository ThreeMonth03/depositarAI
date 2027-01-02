"""Check the flow diagram against the running site's routes."""

import asyncio
import re
import shutil
import subprocess
import sys
from pathlib import Path

import yaml

from depositarai.api.conversation.agents.load import (
    DEFAULT,
    extensions_from_environment,
)
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.show_flow import picture
from depositarai.api.conversation.wire.types import TurnRequest
from tests.api.conversation.fixtures.agents import SETTINGS
from tests.support.dataset_fixtures import ConversationFixture, in_memory
from tests.support.site_flow import route, site_engine

from .fixtures import CHINESE_WORDS, SITE_FLOW, message_path


def show_flow(folder: Path):
    """Draw a site's flow.yaml, which needs no other file."""
    command = "depositarai.api.conversation.show_flow"
    return subprocess.check_output(
        [sys.executable, "-m", command, "--folder", folder], text=True
    )


def test_full_flow_copy_and_literal_diagram(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.setenv("SEARCH_API_LITERAL_SEARCH", "1")
    source = DEFAULT.read_text().replace(": topic", ": subject")
    (tmp_path / "flow.yaml").write_text(source)
    assert "judge" in site_engine(tmp_path).extensions.steps
    site = site_engine(tmp_path, literal=True).extensions
    assert "subject" in site.steps and not site.summary
    shown = show_flow(tmp_path)
    assert "message ==> step_subject\n" in shown
    assert "edit --> step_edit\n" in shown
    assert "<b>LiteralTopic</b><br>Take the words of the visitor" in shown
    assert "JudgeMessage" not in shown
    assert "-.->" not in shown
    assert "summary" not in shown


def test_sorted_next_keys_keep_the_picture_and_the_turn(tmp_path, monkeypatch):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    plan = yaml.safe_load(DEFAULT.read_text())
    (tmp_path / "flow.yaml").write_text(yaml.safe_dump(plan, sort_keys=True))
    default = ConversationEngine(SETTINGS, ConversationFixture())
    sorted_site = site_engine(tmp_path)
    assert message_path(route(sorted_site, "氣候")) == message_path(
        route(default, "氣候")
    )
    assert show_flow(tmp_path).strip() == picture(
        default.extensions.steps, default.extensions.summary
    )


def test_diagram_follows_the_crowded_restart_by_type(tmp_path):
    source = DEFAULT.read_text().replace(": plain", ": fallback")
    source = source.replace(": judge", ": decide")
    (tmp_path / "flow.yaml").write_text(source)
    shown = show_flow(tmp_path)
    assert "step_decide -.->|queue full| step_fallback" in shown
    assert shown.count("-.->") == 1
    assert "step_plan -->|no plan| step_fallback" in shown


def test_shared_model_server_has_no_crowded_route(monkeypatch):
    for role in ("SCOPE", "ANSWER"):
        monkeypatch.setenv(f"SEARCH_API_{role}_ADDRESS", "https://models.test")
    site = extensions_from_environment()
    assert "-.->" not in picture(site.steps, site.summary)


def test_the_picture_names_both_models_that_plan():
    site = extensions_from_environment()
    shown = picture(site.steps, site.summary).splitlines()
    (box,) = (line for line in shown if "<b>PlanSearch</b>" in line)
    assert '<br>Models: question, answer"]' in box


def test_the_diagram_names_missing_summary_rows(tmp_path):
    shutil.copy(SITE_FLOW / "no_summary.py", tmp_path)
    (tmp_path / "flow.yaml").write_text(
        "summary: [{id: skip, class: no_summary.Skip, next: {reply: end}}]"
    )
    shown = show_flow(tmp_path)
    assert 'summary_skip["<b>Skip</b>' in shown
    assert "click summary_skip" not in shown
    assert "%% Missing from summary: collect, write, check" in shown
    assert "Missing from message" not in shown


def test_picture_and_judge_use_the_same_setting(monkeypatch):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    monkeypatch.setenv("SEARCH_API_SCOPE_USE", "answer")
    backend = ConversationFixture()
    engine = ConversationEngine(SETTINGS, backend)
    shown = picture(engine.extensions.steps, engine.extensions.summary)
    assert "scope" not in shown
    assert "-.->" not in shown
    asyncio.run(engine.turn(TurnRequest(query="氣候"), "test"))
    assert not any(op == "scope" for op, *_ in backend.calls)


def test_previous_site_picture_follows_the_steps(previous_site):
    site = previous_site.extensions
    for words, label in (
        (None, "queue full"),
        (yaml.safe_load(CHINESE_WORDS.read_text()), "排隊名額已滿"),
    ):
        shown = picture(site.steps, site.summary, words)
        assert "step_judge ==> step_plan" in shown
        assert "step_plan ==> step_apply" in shown
        assert "step_apply ==> step_search" in shown
        assert f"step_judge -.->|{label}| step_plain" in shown


def test_the_picture_follows_the_path_even_with_an_earlier_target_row():
    site = extensions_from_environment()
    steps = dict(reversed(site.steps.items()))
    shown = picture(steps, site.summary)
    assert "step_read ==> step_judge" in shown
    assert "step_search ==> reply" in shown


def test_the_picture_leads_from_a_message_to_the_summary():
    site = extensions_from_environment()
    shown = picture(site.steps, site.summary)
    usual = re.findall(r"^ +(\w+) ==> (\w+)$", shown, re.MULTILINE)
    ways = dict(usual)
    assert len(ways) == len(usual)
    way = ["message"]
    while way[-1] in ways:
        way.append(ways[way[-1]])
    assert " ".join(way) == (
        "message step_read step_judge step_plan step_apply step_search reply "
        "summary_collect summary_write summary_check overview"
    )
    assert "step_plan -->|no plan| step_plain" in shown
    assert "step_count --> step_apply" not in shown
    assert "step_judge -->|site has agents| step_agents" in shown
    assert "Models: subject model (scope), answer" in shown


def test_the_picture_puts_each_step_into_its_file():
    site = extensions_from_environment()
    shown = picture(site.steps, site.summary)
    frames = re.findall(
        r"subgraph (file\d)\[.*<br>(.*)\"\]\n((?: {12}.*\n)+)", shown
    )
    colors = {color for color, _, _ in frames}
    assert len(colors) == len(frames) == 7
    for color, file, boxes in frames:
        for name, box_color in re.findall(r"(\w+)\[.*:::(\w+)", boxes):
            assert box_color == color.replace("file", "color")
            link = f'src/depositarai/api/conversation/{file}" _blank'
            assert re.search(rf"click {name} href .*{link}", shown)
            assert Path(link.partition('"')[0]).is_file()

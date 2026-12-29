"""Run the guide's examples for annotations and rewritten questions."""

import asyncio
import copy
import json
import os
import re
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.website_backend.overview import overview_query
from tests.support.dataset_fixtures import in_memory
from tests.support.handbook import commands_under
from tests.support.site_flow import search, site_engine, summarize

from .fixtures import rows


def step_of_the_page(suffix=""):
    """Return the code of "Add a step of your own": file, rows and tests."""
    page = Path(f"docs/guide/reading-the-code{suffix}.md").read_text()
    blocks = re.findall(
        r"^( *)```(?:python|yaml)\n(.*?)^\1```$", page, re.M | re.S
    )
    step, end, trial, start, both = (
        textwrap.dedent(text) for _, text in blocks
    )
    return step, end, trial, start, both


@pytest.fixture
def own_step(tmp_path, monkeypatch):
    """Follow the page: a folder with its step and a changed list."""
    monkeypatch.setattr(sys, "path", sys.path.copy())
    folder = tmp_path / "my-site/agents"
    folder.mkdir(parents=True)
    _, end, *_ = step_of_the_page()
    end = yaml.safe_load(end)
    plan = rows()
    assert [row["id"] for row in plan[-2:]] == [row["id"] for row in end[:2]]
    message = [*plan[:-2], *end]
    (folder / "flow.yaml").write_text(yaml.safe_dump({"message": message}))
    (folder / "extensions.yaml").write_text("{}")
    shutil.copy(Path(__file__).parents[1] / "fixtures/our_datasets.py", folder)
    yield folder
    sys.modules.pop("our_datasets", None)


def test_the_step_of_the_page_also_follows_a_literal_search(
    own_step, monkeypatch
):
    """The page says what to change in the list literal."""
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    ours = yaml.safe_load(step_of_the_page()[1])[-1]
    *plan, search = rows("literal")
    assert search["id"] == "search"
    search["next"]["reply"] = ours["id"]
    plan = {"literal": [*plan, search, ours]}
    (own_step / "flow.yaml").write_text(yaml.safe_dump(plan))
    site = site_engine(own_step, literal=True)
    question = TurnRequest(query="氣候", locale="en")
    reply = asyncio.run(site.turn(question, "test"))
    assert reply.result_note.startswith("Datasets from our institute")


def test_the_page_shows_the_step_that_the_tests_use():
    shown = step_of_the_page()
    assert shown == step_of_the_page(".zh-TW")
    fixture = Path(__file__).parents[1] / "fixtures/our_datasets.py"
    assert shown[0] == fixture.read_text()


@pytest.fixture
def new_question(own_step):
    """Go on with the page, to the section that changes the question."""
    *_, start, _ = step_of_the_page()
    first = yaml.safe_load(start)
    file = own_step / "flow.yaml"
    message = yaml.safe_load(file.read_text())["message"]
    topic = copy.deepcopy(first["message"])
    topic[1]["next"] = {"written_out": "topic"}
    plan = {
        "message": [*first["message"], *message[1:]],
        "literal": [*topic, *rows("literal")[1:]],
        "summary": [*first["summary"], *rows("summary")],
    }
    file.write_text(yaml.safe_dump(plan, sort_keys=False))
    shutil.copy(
        Path(__file__).parents[1] / "fixtures/short_names.py", own_step
    )
    yield own_step
    sys.modules.pop("short_names", None)


def test_what_the_page_shows_works_where_a_reader_puts_it(new_question):
    """Also after the reader has entered an ID and names of their own."""
    site = new_question.parent
    for name, old, new in (
        ("our_datasets", '"org-1"', '"3f0c7a52-1b7e-4a55-9a0e-5d1c2b3a4f60"'),
        ("short_names", '"WQ-7": "water', '"RN-2": "rain'),
    ):
        file = new_question / f"{name}.py"
        text = file.read_text()
        assert old in text
        file.write_text(text.replace(old, new))
    _, _, trial, _, second = step_of_the_page()
    (site / "test_our_datasets.py").write_text(trial)
    (site / "test_short_names.py").write_text(second)
    page, heading = "../reading-the-code.md", "Add a step of your own"
    check, test = (
        commands_under(page, heading, block=block).strip().split(" ", 1)
        for block in (1, 2)
    )
    assert check[0] == test[0] == "python"
    # Both files in one run, because each start of Python takes seconds.
    both = test[1].removesuffix("/test_our_datasets.py")
    printed = []
    for words in (check[1], both):
        ended = subprocess.run(
            ["bash", "-c", f'"{sys.executable}" {words}'],
            check=False,
            env={
                **os.environ,
                "HOME": str(site.parent),
                "PYTHONPATH": "src",
                "PYTEST_ADDOPTS": "-p no:cacheprovider",
            },
            stdout=subprocess.PIPE,
            text=True,
        )
        assert not ended.returncode, ended.stdout
        printed.append(ended.stdout)
    assert "ours: our_datasets.CountOurs" in printed[0]
    assert "Missing from" not in printed[0]
    assert "2 passed" in printed[1]


@pytest.mark.parametrize(
    ("typed", "read"),
    [
        ("WQ-7", "water quality monitoring"),
        ("找WQ-7的資料", "找water quality monitoring的資料"),
        ("WQ-70 and AWQ-7", "WQ-70 and AWQ-7"),
        ("WQ-7 " + "a" * 507, "WQ-7 " + "a" * 507),
    ],
)
def test_the_search_and_the_summary_get_the_new_question(
    new_question, typed, read, monkeypatch
):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    site = site_engine(new_question)
    assert (search(site, typed)[0], summarize(site, typed)[0]) == (read, read)
    question, reply = search(site_engine(new_question, literal=True), typed)
    assert (question, reply.status) == (read, "ok")


def test_the_website_gives_the_typed_question_to_the_summary(
    new_question, monkeypatch
):
    """That is why the page has a step for the summary too."""
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    site = site_engine(new_question)
    site.backend.plan = {"kind": "new_search", "topic": "water quality"}
    question, reply = search(site, "WQ-7")
    assert (question, reply.status) == ("water quality monitoring", "ok")
    assert overview_query(reply, "WQ-7") == "WQ-7"


@pytest.fixture
def annotated_engine(own_step, monkeypatch):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    return site_engine(own_step)


@pytest.mark.parametrize(("relevant", "note"), [(None, 1), (3, 1), (0, 0)])
def test_the_step_counts_only_relevant_datasets(
    annotated_engine, relevant, note
):
    """There is no reranker here, so give the step its number."""
    reply = asyncio.run(
        annotated_engine.turn(TurnRequest(query="氣候", locale="en"), "test")
    )
    reply.search.relevant_count = relevant
    step = annotated_engine.extensions.steps["ours"].piece
    _, counted = asyncio.run(step.run(SimpleNamespace(locale="zh-TW"), reply))
    assert counted.result_note.endswith(f"有 {note} 筆")


@pytest.mark.parametrize("fallback", [False, True])
def test_a_step_after_search_can_annotate_both_paths(
    annotated_engine, monkeypatch, caplog, fallback
):
    if fallback:
        annotated_engine.backend.fail = "conversation_plan"
    reply = asyncio.run(
        annotated_engine.turn(TurnRequest(query="氣候"), "test")
    )
    assert reply.status == ("degraded" if fallback else "ok")
    assert reply.search
    checked = TurnResponse.model_validate_json(reply.model_dump_json())
    assert checked.result_note.endswith(" 1 筆")
    step = annotated_engine.extensions.steps["ours"]

    changes = [
        {"result_note": line}
        for line in ("\n", " \t ", "x\ny", " x", "x ", "x\u2028y")
    ]
    if fallback:
        changes.append({"notices": ["1"]})
    for change in changes:

        async def invalid_note(turn, value, change=change):
            return "counted", value.model_copy(update=change)

        monkeypatch.setattr(step.piece, "run", invalid_note)
        invalid = asyncio.run(
            annotated_engine.turn(TurnRequest(query="氣候"), "test")
        )
        assert invalid.status == "unavailable"
        assert invalid.search is None
    if fallback:
        line = json.loads(caplog.messages[-1])
        assert (line["step"], line["failure"]) == (
            "ours",
            "PlainSearch: use result_note instead of notices",
        )


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ("title", "search"),
        ("note", "result_note"),
        ("flag", "log_without_question"),
        ("valid", None),
    ],
)
def test_site_reply_checks_nested_fields_and_keeps_the_original(
    annotated_engine, monkeypatch, caplog, change, field
):
    seen = []

    async def update(turn, value):
        seen.append(value)
        value._stage_trace = {"fixture": True}
        if change == "title":
            value.search.cards[0].title = 42
        elif change == "note":
            value.result_note = ""
        elif change == "flag":
            value.log_without_question = None
        return "counted", value

    annotated_engine.backend.fail = "conversation_plan"
    step = annotated_engine.extensions.steps["ours"].piece
    monkeypatch.setattr(step, "run", update)
    reply = asyncio.run(
        annotated_engine.turn(TurnRequest(query="氣候"), "test")
    )
    if change == "valid":
        assert reply.status == "degraded"
        assert reply is seen[0]
        assert reply._stage_trace == {"fixture": True}
    else:
        assert reply.status == "unavailable"
        line = json.loads(caplog.messages[-1])
        assert line["step"] == "ours"
        assert line["failure"] == f"invalid TurnResponse.{field}"

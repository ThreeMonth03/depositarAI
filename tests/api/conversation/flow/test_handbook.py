"""Check both guides against the code and the paths through a turn."""

import ast
import asyncio
import re
from pathlib import Path

import pytest
import yaml

from depositarai.api.conversation.agents.load import (
    VARIABLE,
    extensions_from_environment,
)
from depositarai.api.conversation.show_flow import picture
from tests.support.dataset_fixtures import in_memory
from tests.support.handbook import commands_under
from tests.support.site_flow import route, site_engine

from .fixtures import CHINESE_WORDS, message_path


def test_message_paths(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("SEARCH_API_SCOPE_USE", raising=False)
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    engine = site_engine(tmp_path)
    path = message_path(route(engine, "氣候"))
    assert path == (
        "read —read→ judge —judged→ plan —planned→ "
        "apply —committed→ search —reply→ ok"
    )
    engine.backend.scope = {"decision": "unsafe"}
    refused = message_path(route(engine, "氣候"))
    assert refused == "read —read→ judge —refused→ unsafe"
    with capsys.disabled():
        print("", path, refused, sep="\n")
    for suffix, heading in (
        ("", "How the search API handles a message"),
        (".zh-TW", "搜尋 API 如何處理一則訊息"),
    ):
        page = f"../reading-the-code{suffix}.md"
        assert commands_under(page, heading, "text").splitlines() == [
            path,
            refused,
        ]


def _guide_symbols(path: Path):
    source = path.read_text()
    if path.suffix == ".ts":
        return set(re.findall(r"\bfunction (\w+)", source))
    tree = ast.parse(source)
    declarations = (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
    names = {
        node.name for node in ast.walk(tree) if isinstance(node, declarations)
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            names.update(
                f"{node.name}.{child.name}"
                for child in node.body
                if isinstance(child, declarations)
            )
    names.update(
        node.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)
    )
    names.update(
        node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)
    )
    names.update(
        word
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
        for word in re.findall(r"\b[a-zA-Z_]\w*\b", node.value)
    )
    return names


def _missing_guide_names(page: str, sources: dict[str, set[str]]):
    missing = []
    for line in page.splitlines():
        if not line.startswith("|"):
            continue
        cells = line.split("|")
        if cells[3].startswith(" `tests/"):
            cells = cells[:3]
        files = [
            name
            for name in re.findall(r"\[([^]]+)\]", line)
            if name in sources
        ]
        if not files:
            continue
        names = re.findall(r"`([a-zA-Z_]\w*(?:\.\w+)?)`", cells[2])
        if cells[3:] and "[" in cells[3] and not names:
            names = re.findall(r"`([a-zA-Z_]\w*(?:\.\w+)?)`", cells[3])
        if len(names) == len(files):
            missing.extend(
                (name, [file])
                for name, file in zip(names, files, strict=True)
                if name not in sources[file]
            )
        else:
            missing.extend(
                (name, files)
                for name in names
                if not any(name in sources[file] for file in files)
            )
    return missing


@pytest.mark.parametrize("suffix", ["", ".zh-TW"])
def test_the_handbook_names_the_code_in_each_file(suffix):
    page = Path(f"docs/guide/reading-the-code{suffix}.md").read_text()
    links = dict(re.findall(r"^\[([^]]+)\]: .*?/blob/main/(.*)$", page, re.M))
    sources = {
        name: _guide_symbols(Path(path))
        for name, path in links.items()
        if path.endswith((".py", ".ts"))
    }
    assert not (missing := _missing_guide_names(page, sources)), missing

    # The examples also refer to code outside the function tables.
    sources["planning.py"] = _guide_symbols(
        Path("src/depositarai/api/conversation/planning.py")
    )
    sources["catalog_counts.py"] = _guide_symbols(
        Path("src/depositarai/api/conversation/catalog_counts.py")
    )
    sources["load.py"] = _guide_symbols(
        Path("src/depositarai/api/conversation/agents/load.py")
    )
    sources["turn_replies.py"] = _guide_symbols(
        Path("src/depositarai/api/conversation/wire/turn_replies.py")
    )
    sources["types.py"] = _guide_symbols(
        Path("src/depositarai/api/conversation/wire/types.py")
    )
    sources["web_spec_server.py"] = _guide_symbols(
        Path("tests/support/web_spec_server.py")
    )
    missing = []
    # FastAPI examples are on the left of the last table.
    examples = re.sub(r"^\|[^|]+\|", "|", page, flags=re.M)
    for name in re.findall(r"`([A-Za-z_]\w*)`", examples):
        if name in {
            "p",
            "s",
            "n",
            "c",
            "GET",
            "include",
            "message",
            "summary",
            "install",
        }:
            continue
        if not any(name in symbols for symbols in sources.values()):
            missing.append(name)
    assert not missing, missing
    for path in re.findall(r"`(tests/[\w/]+(?:\.py)?)`", page):
        assert Path(path).exists()
    # The debugger stops at a specific line in the named function.
    statements = re.findall(r"`(\w+ = [^`]+)`", page)
    actions = Path(links["actions.py"]).read_text()
    for statement in statements:
        assert statement in actions
    for name in re.findall(
        r"`(\w+)`[^\n]*?\[actions.py\]|\[actions.py\][^`]*`(\w+)`", page
    ):
        assert (name[0] or name[1]) in sources["actions.py"]
    for expression in re.findall(r'`(path\("healthz"[^`]+)`', page):
        assert expression in Path(links["website app.py"]).read_text()
    for path, name in re.findall(
        r"(tests/[\w/]+\.py)\s*\\?\s*-k (test_\w+)", page
    ):
        assert any(
            symbol.startswith(name) for symbol in _guide_symbols(Path(path))
        )


def test_the_handbook_shows_the_running_flow(monkeypatch):
    monkeypatch.delenv(VARIABLE, raising=False)
    site = extensions_from_environment()
    chinese = Words(yaml.safe_load(CHINESE_WORDS.read_text()))
    for suffix, words in (("", None), (".zh-TW", chinese)):
        page = Path(f"docs/guide/reading-the-code{suffix}.md").read_text()
        shown = page.split("```mermaid\n")[1].split("```")[0]
        assert shown == picture(site.steps, site.summary, words) + "\n"
    assert chinese.asked == set(chinese)


class Words(dict):
    """The words of a picture, and what the picture asked for."""

    def __init__(self, words):
        super().__init__(words)
        self.asked = set()

    def get(self, text, default=None):
        self.asked.add(text)
        return super().get(text, default)

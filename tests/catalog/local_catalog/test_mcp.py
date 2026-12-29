"""Check protocol negotiation, tool responses and the server reader cache."""

import json
import re
import shlex
import subprocess
import sys
from datetime import datetime

import pytest

from tests.support.catalog_export import SKILL, package, write

from .fixtures import PROGRAM, QUERY, file


@pytest.mark.parametrize("legacy", [True, False])
def test_mcp_pipes(catalog, legacy):
    def request(method, **params):
        if not legacy:
            params["_meta"] = {
                "io.modelcontextprotocol/protocolVersion": "2026-07-28"
            }
        return {
            "jsonrpc": "2.0",
            "id": len(messages),
            "method": method,
            "params": params,
        }

    messages = []
    if legacy:
        messages.append(request("initialize", protocolVersion="2025-11-25"))
        messages.append(
            {"jsonrpc": "2.0", "method": "notifications/initialized"}
        )
    else:
        messages.append(request("server/discover"))
    messages.append(request("tools/list"))
    page = SKILL.read_text()
    search, inspect = re.search(
        r"Call\s+`(\w+)` .*?then `(\w+)`", page
    ).groups()
    ref = catalog["search_datasets"](**QUERY)["items"][0]["ref"]
    arguments = json.loads(re.search(r"with `(\{.*?\})`", page)[1])
    for name, args in [
        (search, QUERY),
        ("search_datasets", {"year": "民國113年"}),
        ("search_datasets", {"sql": "DELETE FROM datasets"}),
        ("search_datasets", {"terms": ["no such phrase"]}),
        (inspect, dict.fromkeys(arguments, ref)),
        ("overview", QUERY),
        ("overview", {"limit": 1}),
        ("overview", {"columns_all": ["a"], "columns_any": ["b"]}),
    ]:
        messages.append(request("tools/call", name=name, arguments=args))

    command = re.search(r"`(python3 [^`]+ mcp)`", page)[1]
    python, *args = shlex.split(command)
    assert python == "python3" and args[0] == PROGRAM.name
    proc = subprocess.run(
        [sys.executable, PROGRAM, *args[1:]],
        capture_output=True,
        check=True,
        input=b"".join(json.dumps(m).encode() + b"\n" for m in messages),
        timeout=30,
    )
    replies = [json.loads(line) for line in proc.stdout.splitlines()]
    assert [r["id"] for r in replies] == [
        m["id"] for m in messages if "id" in m
    ]
    hello, listing, found, bad, sql, empty, detail, overview, limit, modes = [
        r["result"] for r in replies
    ]
    assert hello["protocolVersion"] == (
        "2025-11-25" if legacy else "2026-07-28"
    )
    assert "tools" in hello["capabilities"]
    assert [t["name"] for t in listing["tools"]] == [
        "search_datasets",
        "inspect_dataset",
        "overview",
    ]
    properties = [t["inputSchema"]["properties"] for t in listing["tools"]]
    assert properties[2] == {
        k: v
        for k, v in properties[0].items()
        if k not in ("cursor", "limit", "include_uncertain")
    }
    assert limit["isError"] and modes["isError"]
    assert overview["structuredContent"] == catalog["overview"](**QUERY)
    assert len(overview["content"][0]["text"]) <= 6000
    description = listing["tools"][0]["description"]
    assert "without.year" in description and "12" in description
    assert "uncertain" in description
    for result in (found, detail, empty, overview):
        assert not result["isError"]
        assert (
            json.loads(result["content"][0]["text"])
            == result["structuredContent"]
        )
    assert found["structuredContent"]["matched"] == 1
    assert (
        detail["structuredContent"]["ref"]
        == found["structuredContent"]["items"][0]["ref"]
    )
    assert bad["isError"] and "2024" in bad["content"][0]["text"]
    assert sql["isError"]
    assert empty["structuredContent"]["matched"] == 0


def test_mcp_limits_files_after_ranking(catalog, tmp_path):
    files = [file(f"river-{i:04d}") for i in range(999)]
    files[-1]["name"] = "river-flow"
    files.append(file("summary", "PDF"))
    write(
        tmp_path,
        package(1, resources=[file("river")]),
        package(2, resources=files),
    )
    args = {"terms": ["river", "flow"], "format": "CSV", "limit": 1}
    full = catalog["search_datasets"](**args)
    [first] = full["items"]
    assert len(first["files"]) == 999
    assert first["files"][-1]["hits"] == {"name": ["flow", "river"]}

    def ask(name, **arguments):
        params = {"name": name, "arguments": arguments}
        reply = catalog["respond"]("tools/call", params)
        data = reply["structuredContent"]
        assert json.loads(reply["content"][0]["text"]) == data
        return data

    result = ask("search_datasets", **args)
    [item] = result["items"]
    assert item["files"] == first["files"][:3]
    assert item["files_total"] == 1000
    assert item["files_matched"] == 999
    assert item["files_truncated"] is True
    assert result["by_evidence"] == full["by_evidence"]
    assert result["next"] == full["next"]
    [second] = ask("search_datasets", **args, cursor=result["next"])["items"]
    assert second["files_matched"] == second["files_total"] == 1
    assert second["files_truncated"] is False
    detail = ask("inspect_dataset", ref=item["ref"])
    assert len(detail["files"]) == 1000
    assert detail["files"][-1]["name"] == "summary"


@pytest.mark.parametrize(
    ("built", "expected"),
    [
        ("2026-01-02T00:00:00+00:00", None),
        ("2026-01-01T23:59:59+00:00", 7),
        ("2026-01-01T08:00:00+08:00", 8),
        ("2026-01-10T00:00:00+00:00", None),
        ("bad", None),
        (None, None),
    ],
)
def test_mcp_copy_age(catalog, monkeypatch, built, expected):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 1, 9, tzinfo=tz)

    monkeypatch.setitem(catalog["call"].__globals__, "datetime", Clock)

    def read():
        return {"built": built}, "snapshot", []

    result = catalog["call"]({"name": "search_datasets"}, read)
    assert result["built"] == built
    if expected is None:
        assert "age_days" not in result
    else:
        assert result["age_days"] == expected


def test_server_reuses_unchanged_data_and_reopens_replacements(
    catalog, tmp_path, monkeypatch
):
    read = catalog["server_reader"]()
    original = catalog["read_catalog"]
    calls = []

    def load():
        calls.append(1)
        return original()

    monkeypatch.setitem(original.__globals__, "read_catalog", load)

    def ask(name, **args):
        params = {"name": name, "arguments": args}
        return catalog["respond"]("tools/call", params, read)

    first = ask("search_datasets", terms=["flow"], limit=1)
    ref = first["structuredContent"]["items"][0]["ref"]
    for _ in range(2):
        detail = ask("inspect_dataset", ref=ref)["structuredContent"]
        assert "text" not in detail["files"][0]
        assert ask("search_datasets", terms=["flow"]) == first
    assert len(calls) == 1

    write(tmp_path, package(1, title="New catalog"))
    assert ask("inspect_dataset", ref=ref)["isError"]
    updated = ask("search_datasets")["structuredContent"]
    assert updated["items"][0]["title"] == "New catalog"
    assert len(calls) == 2
    (tmp_path / "catalog.sqlite").unlink()
    assert ask("search_datasets")["isError"]


@pytest.mark.parametrize(
    ("requested", "expected"),
    [
        ("2025-06-18", "2025-06-18"),
        ("2025-11-25", "2025-11-25"),
        ("2025-03-26", "2025-11-25"),
        ("2026-07-28", "2025-11-25"),
        ("unsupported", "2025-11-25"),
    ],
)
def test_initialize_negotiates_the_session_revision(
    catalog, requested, expected
):
    params = {"protocolVersion": requested}
    hello = catalog["respond"]("initialize", params)
    assert hello["protocolVersion"] == expected
    discovery = catalog["respond"]("server/discover", {})
    assert discovery["protocolVersion"] == "2026-07-28"

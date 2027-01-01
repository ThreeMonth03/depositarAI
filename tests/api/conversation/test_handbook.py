"""Run the API and website examples against the catalog that readers use."""

import asyncio
import json
import re
import runpy
import shlex
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path
from urllib.parse import urlsplit

import anyio
import httpx
import pytest
import tomllib
from asgi_lifespan import LifespanManager
from uvicorn.main import main

from depositarai.api.retrieval.schemas import FilterSuggestion
from tests.support import web_fixture, web_spec_server
from tests.support.asgi_client import ASGITestClient
from tests.support.asyncio_support import require_thread_wakeup
from tests.support.handbook import PAGES, commands_under

API = "../reference/api.md"
WEBSITE = "../reference/website-api.md"
SEARCH_EXAMPLE = "Try the search API with invented data"
FOLLOW = "Ask a follow-up"
GUIDE = PAGES.parent
ORIGIN = "http://127.0.0.1:8080"
ROOT = GUIDE.parents[1]


def example(heading, block=1):
    return json.loads(commands_under(API, heading, "json", block))


@pytest.fixture
def client():
    setting, python, *options = shlex.split(
        commands_under(API, SEARCH_EXAMPLE)
    )
    assert setting == "PYTHONPATH=src"
    assert python == "python3"
    # Parse the launch command without opening a listener.
    assert options[:3] == ["-B", "-m", "uvicorn"]
    with main.make_context(python, options[3:]) as context:
        args = context.params
    assert args["factory"]
    assert args["app"] == "tests.support.web_fixture:conversation"
    with ASGITestClient(web_fixture.conversation()) as server:
        yield server, args["port"]


def post(client, body, path="/v1/turn", **headers):
    server, _ = client
    headers["Authorization"] = "Bearer " + web_fixture.KEY
    reply = server.post(path, json=body, headers=headers)
    assert reply.status_code == 200, reply.text
    return reply.json()


def test_the_program_prints_the_documented_reply(
    client, monkeypatch, tmp_path, capsys
):
    server, port = client

    def send(url, **options):
        address = urlsplit(url)
        assert address.hostname == "127.0.0.1"
        assert address.port == port
        assert options["json"] == example(SEARCH_EXAMPLE)
        return server.post(url, **options)

    monkeypatch.setattr(httpx, "post", send)
    script = tmp_path / "example.py"
    script.write_text(commands_under(API, SEARCH_EXAMPLE, "python"))
    runpy.run_path(str(script))
    printed = json.loads(capsys.readouterr().out)
    shown = example(SEARCH_EXAMPLE, 2)
    search = printed.pop("search")
    assert len(search["cards"]) == 5
    assert printed["state"]["time"] == {"start": "2024", "end": "2024"}
    assert search["cards"][0]["dataset_id"].endswith("002")
    assert printed["timing_ms"]["total"] >= 0
    del shown["timing_ms"]
    excerpt = shown.pop("search")
    (first,) = excerpt.pop("cards")
    card = search["cards"][0]
    assert {key: card[key] for key in first} == first
    assert {key: search[key] for key in excerpt} == excerpt
    assert {key: printed[key] for key in shown} == shown


def test_the_follow_up_and_edit_keep_the_year(client):
    state = post(client, example(SEARCH_EXAMPLE))["state"]
    follow = example(FOLLOW)
    edit = example("Conditions")
    assert follow["state"] == edit["state"] == state
    reply = post(client, follow)
    assert post(client, edit)["state"] == reply["state"]
    assert reply["state"] == {
        **state,
        "formats": example(FOLLOW, 2)["added"]["formats"],
    }
    assert reply["state"]["formats"]["include"] == ["CSV"]
    changes = reply["changes"]
    assert set(changes) == {"added", "removed", "kept"}
    for name, fields in example(FOLLOW, 2).items():
        empty = dict.fromkeys(state)
        assert changes[name] == {**empty, "topic": "", **fields}


def test_changing_the_year_keeps_the_topic_and_format(client):
    state = post(client, example(FOLLOW))["state"]
    section = (PAGES / API).read_text().split("## " + FOLLOW)[1]
    field = re.search(r'`("query": "[^"]+")`', section)[1]
    changed = post(client, {**json.loads("{" + field + "}"), "state": state})
    year = {"start": "2022", "end": "2022"}
    assert changed["state"] == {**state, "time": year}
    assert changed["changes"]["removed"]["time"] == state["time"]
    assert changed["changes"]["added"]["time"] == year
    assert changed["changes"]["kept"]["formats"] == state["formats"]
    assert changed["search"]["cards"][0]["condition_parts"] == {
        "time": "match",
        "formats": "match",
    }


def test_the_question_about_the_cards_says_which_one_it_means(client):
    first = post(client, example(SEARCH_EXAMPLE))
    body = example("Ask about the cards")
    assert body["state"] == first["state"]
    shown = [card["dataset_id"] for card in first["search"]["cards"]]
    assert body["previous_dataset_ids"] == shown[:3]
    assert body["focused_dataset_id"] == shown[0]
    post(client, body)


def test_the_inline_examples(client):
    page = (PAGES / API).read_text()
    fields = {
        name: json.loads(value)
        for name, value in re.findall(
            r"^\| `(\w+)` \| .*?`(\{.+?\})`", page, re.M
        )
    }
    context = fields.pop("context")
    first = post(client, {**example(SEARCH_EXAMPLE), "context": context})
    assert first["state"]["time"]["start"] == "2024"
    assert first["search"]["context_used"]["reference_date"] == "2026-10-16"
    state = {**first["state"], **fields}
    reply = post(client, {**example(FOLLOW), "state": state})
    assert reply["state"]["time"] == fields["time"]
    assert reply["state"]["formats"]["exclude"] == ["ZIP"]
    assert reply["search"]["cards"][0]["condition_status"] == "match"
    suggestions = re.search(r"`(\[\{.*?\}\])`", page)[1]
    (item,) = json.loads(suggestions)
    suggestion = FilterSuggestion.model_validate(item)
    assert suggestion.count == 6
    assert suggestion.group == "formats_include"


def test_the_other_addresses(client):
    page = (PAGES / API).read_text()
    paths = re.findall(r"^\| `GET ([^\s`]+)`", page, re.M)
    server, _ = client
    health, ready, version = [
        server.get(
            path, headers={"Authorization": "Bearer " + web_fixture.KEY}
        )
        for path in paths
    ]
    assert server.get(paths[0]).json()["status"] == "ok"
    assert health.status_code == 200
    assert ready.json()["ready"]
    assert ready.json()["documents"] == 5
    assert version.json()["free_text_search_answers"] is False
    assert version.json()["dataset_overview"] is True
    assert version.json()["eligibility"]["count"] == 0


def test_the_place_choice_uses_the_returned_codes(client):
    edit = example("Conditions", 2)
    value = edit["value"]
    server, _ = client
    auth = {"Authorization": "Bearer " + web_fixture.KEY}
    version = server.get("/v1/version", headers=auth).json()
    page = (PAGES / API).read_text()
    header = re.search(r"`(X-[^`]+-Contract)`", page)
    headers = {header[1]: str(version["conversation_contract_version"])}
    query = value["name"] + example(SEARCH_EXAMPLE)["query"]
    reply = post(client, {"query": query}, **headers)
    (notice,) = reply["notice_details"]["notices"]
    assert notice["code"] == "ambiguous_place"
    assert notice["params"]["value"] == value["name"]
    assert value["code"] in notice["params"]["codes"]
    chosen = post(client, {"state": reply["state"], "edit": edit}, **headers)
    assert chosen["state"]["place"].endswith(":" + value["code"])


def test_the_error_and_summary(client):
    server, _ = client
    response = server.post(
        "/v1/turn",
        headers={"Authorization": "Bearer " + web_fixture.KEY},
        json={},
    )
    assert response.status_code == 422
    error = response.json()
    shown = example("When it fails")
    assert re.fullmatch("[0-9a-f]{32}", shown["request_id"])
    assert re.fullmatch("[0-9a-f]{32}", error["request_id"])
    assert error["error"] == shown["error"]
    summary = example("The summary")
    search = post(client, {"query": summary["query"]})["search"]
    assert (
        summary["catalog_manifest_sha256"] == search["catalog_manifest_sha256"]
    )
    assert summary["dataset_ids"] == [
        card["dataset_id"] for card in search["cards"][:2]
    ]
    overview = post(client, summary, "/v1/overview")
    assert overview["status"] == "none"
    assert overview["sentences"] == []


@pytest.mark.parametrize(
    ("page", "heading"),
    [
        ("try-it.md", "Start the website"),
        ("try-it.zh-TW.md", "啟動網站"),
    ],
)
def test_the_demo_uses_the_website_scripts(page, heading):
    commands = [
        line.strip()
        for block in range(1, 4)
        for line in commands_under(
            "../" + page, heading, block=block
        ).splitlines()
        if line.strip()
    ]
    readme = commands_under(ROOT / "README.md", "Try it on your machine")
    assert commands == readme.splitlines()
    clone, change, install, build, launch = map(shlex.split, commands)
    assert clone[:2] == ["git", "clone"]
    assert change == ["cd", Path(clone[2]).stem]
    assert install[0] == "bash"
    assert (ROOT / install[1]).is_file()
    project = ROOT / install[2]
    assert (project / "package-lock.json").is_file()
    scripts = json.loads((project / "package.json").read_text())["scripts"]
    assert build[:4] == ["npm", "--prefix", project.name, "run"]
    assert "vite build" in scripts[build[4]]
    uv, run, project_flag, folder, group_flag, group, *start = launch
    assert (uv, run, project_flag, group_flag) == (
        "uv",
        "run",
        "--project",
        "--only-group",
    )
    config = tomllib.loads((ROOT / folder / "pyproject.toml").read_text())
    assert config["dependency-groups"][group]
    assert start[:4] == build[:4]
    module = shlex.split(scripts[start[4]])[-1]
    assert module == "tests.support.web_spec_server"


@asynccontextmanager
async def example_site(monkeypatch):
    """Yield a client of the website that web_spec_server starts."""
    site = web_spec_server.site(web_fixture.website(ORIGIN, "http://api"))
    client = httpx.AsyncClient
    async with (
        LifespanManager(web_fixture.conversation()) as api,
        LifespanManager(site) as web,
        client(
            transport=httpx.ASGITransport(app=web.app), base_url=ORIGIN
        ) as browser,
    ):
        transport = httpx.ASGITransport(app=api.app)
        monkeypatch.setattr(
            httpx,
            "AsyncClient",
            lambda **options: client(transport=transport, **options),
        )
        yield browser


async def demo(monkeypatch, questions):
    async with example_site(monkeypatch) as browser:
        headers = {"Origin": ORIGIN}

        async def send(path, **body):
            reply = await browser.post(
                "/api/" + path, json=body, headers=headers
            )
            assert reply.status_code == 200, reply.text
            return reply.json()

        async def start():
            headers.pop("Authorization", None)
            session = await send("session")
            headers["Authorization"] = "Bearer " + session["token"]
            return session["version"]

        first, second, third = questions
        initial = await send("turn", query=first, version=await start())
        changed = await send("turn", query=second, version=initial["version"])
        fresh = await send("turn", query=third, version=await start())
        summary = await send("overview", version=fresh["version"])
        return (
            initial["result"],
            changed["result"],
            fresh["result"],
            summary["overview"],
        )


@pytest.mark.parametrize(
    ("page", "heading", "quote", "topic"),
    [
        ("try-it.md", "Search", r"`([^`]+)`", "coastal erosion"),
        ("try-it.zh-TW.md", "開始搜尋", "「([^」]+)」", "海岸侵蝕"),
    ],
)
def test_the_demo_searches(monkeypatch, page, heading, quote, topic):
    text = (GUIDE / page).read_text().split(f"## {heading}\n", 1)[1]
    first, second, third = re.findall(r"^\d\. (.*)", text, re.M)
    questions = [
        re.search(quote, first)[1],
        re.search(quote, second)[1],
        re.findall(quote, third)[-1],
    ]
    reply, changed, fresh, overview = asyncio.run(demo(monkeypatch, questions))
    state = reply["state"]
    assert state["topic"] == topic
    assert state["time"] == {"start": "2024", "end": "2024"}
    assert state["formats"]["include"] == ["CSV"]
    cards = reply["search"]["cards"]
    confirmed = sum(card["condition_status"] == "match" for card in cards)
    promised = re.search(r"(\w+) (?:confirmed|筆確認符合)", first)[1]
    assert confirmed == {"four": 4, "4": 4}[promised]
    assert len(cards) == 5
    assert cards[-1]["condition_status"] == "unknown"
    assert cards[0]["dataset_id"].endswith("002")
    assert changed["state"] == {
        **state,
        "time": {"start": "2022", "end": "2022"},
    }
    assert changed["changes"]["kept"]["formats"] == state["formats"]
    assert fresh["search"]["relevant_count"] == 2
    assert fresh["state"]["time"] is None
    assert fresh["state"]["formats"] is None
    assert overview["status"] == "ok"
    assert overview["sentences"][0]["sources"] == [1, 2]


class ThreadTransport(httpx.BaseTransport):
    """Pass the requests of a program in a thread to the event loop."""

    def __init__(self, browser):
        self.browser = browser

    def handle_request(self, request):
        reply = anyio.from_thread.run(self.browser.send, request)
        return httpx.Response(
            reply.status_code, headers=reply.headers, content=reply.content
        )


def test_the_program_for_the_website_gets_a_longer_list(
    monkeypatch, tmp_path, capsys
):
    require_thread_wakeup()
    script = tmp_path / "example.py"
    program = commands_under(WEBSITE, "The requests of the website", "python")
    script.write_text(program.replace("http://127.0.0.1:PORT", ORIGIN))

    async def run():
        async with example_site(monkeypatch) as browser:
            transport = ThreadTransport(browser)
            monkeypatch.setattr(
                httpx, "Client", partial(httpx.Client, transport=transport)
            )
            return await anyio.to_thread.run_sync(runpy.run_path, str(script))

    names = asyncio.run(run())
    result = names["reply"]["result"]
    assert names["version"] == len(names["steps"])
    assert result["state"]["formats"]["include"] == ["CSV", "PDF"]
    cards = result["search"]["cards"]
    assert len({card["dataset_id"] for card in cards}) == 20
    shown = [
        f"{card['dataset_id']} {card['title']} {card['url']}" for card in cards
    ]
    # The stand-ins write their logs between these lines, or after them.
    printed = capsys.readouterr().out.splitlines()
    assert [line for line in printed if line in shown] == shown


def test_the_website_answers_an_error_with_a_code(monkeypatch):
    shown = json.loads(commands_under(WEBSITE, "When it fails", "json"))

    async def run():
        async with example_site(monkeypatch) as browser:
            question = {"query": "找颱風路徑", "version": 0}
            return [
                await browser.post(
                    "/api/turn", json=question, headers={"Origin": origin}
                )
                for origin in ("http://example.org", ORIGIN)
            ]

    foreign, no_token = asyncio.run(run())
    assert foreign.status_code == 403
    assert foreign.json() == shown
    assert no_token.status_code == 401
    assert no_token.json() == {"error": {"code": "session_required"}}


def test_the_readme_searches(client):
    page = (ROOT / "README.md").read_text()
    query = re.search(r"^> (.*)", page, re.M)[1]
    reply = post(client, {"query": query})
    assert reply["state"]["time"]["start"] == "2024"
    assert reply["state"]["formats"]["include"] == ["CSV"]
    assert reply["search"]["cards"][0]["title"] == "臺北市河川水質監測紀錄"
    demo = re.search(r"search for `([^`]+)`", page)[1]
    cards = post(client, {"query": demo})["search"]["cards"]
    assert sum(card["condition_status"] == "match" for card in cards) == 4

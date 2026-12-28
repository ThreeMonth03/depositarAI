"""Read the page of a dataset through the website and the search API."""

import json
import re
from contextlib import closing
from dataclasses import replace
from functools import partial
from html import escape, unescape
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from depositarai import eligibility
from depositarai.api.conversation import app as api
from depositarai.api.conversation import dataset_check
from depositarai.api.conversation.wire.types import DatasetCheck
from depositarai.website_backend import app as website
from depositarai.website_backend import dataset_page, upstream
from depositarai.website_backend.origin import NATIVE_PUBLIC_PREFIX
from tests.support.asgi_client import ASGITestClient
from tests.support.dataset_fixtures import KEY, ConversationFixture
from tests.support.described_datasets import (
    COMPLETE,
    GAPS,
    LONG,
    DescribedDatasets,
)
from tests.support.web_support import SETTINGS

CSS = Path(__file__).resolve().parents[2] / "web/src/dataset-page.css"


class Reading(HTMLParser):
    """The words of each element with a class, and the links."""

    def __init__(self, html):
        super().__init__()
        self.links, self.classes, self.tags = [], set(), []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        self.tags.append(tag)
        self.classes |= set(fields.get("class", "").split())
        if tag == "a":
            self.links.append(fields["href"])


def entries(html):
    """Return the class, the words and the points of each entry."""
    rows = re.findall(
        r'<li class="(\w+)">.*?<b>(.*?)</b>\s*<span class="value">(.*?)'
        r'</span>\s*<span class="points">(.*?)</span></li>',
        html,
        re.S,
    )
    return {
        name: (state, unescape(value), points)
        for state, name, value, points in rows
    }


@pytest.fixture
def site(tmp_path, monkeypatch):
    """Connect the website with an API that has the invented catalog."""
    key = tmp_path / "key"
    key.write_text(KEY)
    key.chmod(0o600)
    withdrawn = tmp_path / eligibility.FILE_NAME
    withdrawn.write_bytes(eligibility.encode(0, {}))
    with closing(DescribedDatasets(eligibility_root=tmp_path)) as catalog:
        settings = replace(catalog.settings, key_file=key)
        server = SimpleNamespace(
            app=api.create_app(settings, ConversationFixture())
        )

        async def call(scope, receive, send):
            await server.app(scope, receive, send)

        monkeypatch.setattr(
            upstream.httpx,
            "AsyncClient",
            partial(httpx.AsyncClient, transport=httpx.ASGITransport(call)),
        )
        web = replace(SETTINGS, key_file=key)
        with ASGITestClient(website.create_app(web)) as client:
            yield SimpleNamespace(
                get=client.get,
                request=client.request,
                settings=web,
                catalog=settings,
                server=server,
                withdrawn=withdrawn,
            )


def test_a_complete_description(site):
    reply = site.get(f"/dataset/{COMPLETE}?lang=zh-TW")
    assert reply.status_code == 200
    html = reply.text
    assert '<html lang="zh-Hant-TW">' in html
    assert '<meta name="robots" content="noindex">' in html
    assert "<strong>10</strong> / 10" in html
    assert "發布者寫了 10 項。" in html.replace("\u00a0", " ")
    assert "先補" not in html
    found = entries(html)
    assert list(found) == [
        *("描述", "關鍵字", "資料期間", "地點", "語言", "資料類型"),
        *("製作過程", "授權", "檔案格式", "發布單位"),
    ]
    assert {(state, points) for state, _, points in found.values()} == {
        ("stated", "1")
    }
    assert found["資料期間"][1] == "2021-01-04 到 2023-12-25"
    assert found["授權"][1] == "CC BY 4.0"
    assert found["關鍵字"][1].endswith("等 5 個")
    # Two files have the same columns, and nobody has read the picture.
    assert "<h3>2021-2022.csv、2023.csv</h3>" in html
    assert "5 個欄位，這些檔案都一樣" in html
    assert "另外 1 個檔案，目前沒有讀出欄位。" in html
    assert "bay@" not in html and "email" not in html
    assert "嘉義" in found["地點"][1]


def test_gaps_name_what_to_add_first(site):
    html = site.get(f"/dataset/{GAPS}?lang=en").text
    assert '<html lang="en">' in html
    assert "<strong>2.5</strong> / 10" in html
    counts = "1 from the publisher, 3 found by this site, 6 missing."
    assert counts in html.replace("\u00a0", " ")
    assert "Add “Licence” first" in html
    assert "With it, the score is at least 3.5." in html
    found = entries(html)
    end = "The publisher hasn't confirmed it."
    assert found["Period"] == (
        "read",
        f"Found in the title: 2023. {end}",
        "0.5",
    )
    assert (
        found["Language"][1]
        == f"Found in the title or the description: Chinese. {end}"
    )
    assert found["Description"][::2] == ("missing", "0")
    assert found["Licence"][1].startswith("Not given. Nobody knows")
    assert "This row looks like data" in html
    assert "first row" not in html
    assert "<li>120.4512</li>" in html
    assert "No publisher given" in html


def test_texts_of_the_catalog_are_escaped_and_cut(site):
    html = site.get(f"/dataset/{LONG}?lang=en").text
    assert "&quot;unverified&quot;" in html
    assert "Weather &amp; Climate Group" in html
    # It ends after a whole word.
    assert entries(html)["Description"][1].endswith(" means that…")
    assert "No columns read from 8 other files so far." in html
    assert "13 columns" in html
    assert html.count("<li>…</li>") == 1


def test_no_text_of_a_reply_can_write_html():
    bad = '<script>"&'
    item = {"words": {"zh": bad, "en": bad}}
    states = [
        {**item, "state": "stated", "source": ""},
        *(
            {**item, "state": "read", "source": source}
            for source in ("title", "text", "files", "coordinates")
        ),
        {**item, "state": "unreadable", "source": ""},
        {**item, "state": "missing", "source": ""},
    ]
    names = [key for _, keys in dataset_page._GROUPS for key in keys]
    check = DatasetCheck.model_validate(
        {
            **dict.fromkeys(("title", "url", "publisher"), bad),
            "modified": bad,
            "file_count": 2,
            "rules": 1,
            "score": 1,
            "items": dict(zip(names, states + states)),
            "missing": ["licence"],
            "tables": [
                {
                    "files": [bad],
                    "columns": [bad],
                    "count": None,
                    "named": True,
                }
            ],
        }
    )
    for language in ("zh-TW", "en"):
        page = dataset_page._Page(language, f"/dataset/{bad}")
        html = page.check(check).decode()
        assert "<script" not in html
        assert html.count(escape(bad)) > 15
        assert "%3Cscript%3E%22%26?lang=" in html


def test_the_page_needs_no_script_and_has_its_styles(site):
    reply = site.get(f"/dataset/{LONG}")
    page = Reading(reply.text)
    assert not {"script", "img", "form", "style"} & set(page.tags)
    assert "set-cookie" not in reply.headers
    assert reply.headers["cache-control"] == "no-store"
    assert "script-src 'self'" in reply.headers["content-security-policy"]
    assert reply.headers["x-content-type-options"] == "nosniff"
    styles = CSS.read_text()
    for name in re.findall(r'@import "(.+)";', styles):
        styles += (CSS.parent / name).read_text()
    # A class without a rule is a typing error in one of the two.
    assert {name for name in page.classes if f".{name}" not in styles} == set()
    head = site.request("HEAD", f"/dataset/{LONG}")
    assert (head.status_code, head.content) == (200, b"")


@pytest.mark.parametrize(
    ("link", "browser", "expected"),
    [
        ("?lang=en", "zh-TW,zh;q=0.9", "en"),
        ("?lang=zh-TW", "en-US", "zh-Hant-TW"),
        ("", "zh-TW,zh;q=0.9,en;q=0.8", "zh-Hant-TW"),
        ("", "zh", "zh-Hant-TW"),
        ("", "en-US,zh-TW;q=0.9", "en"),
        ("?lang=fr", "de", "en"),
        ("", "", "en"),
    ],
)
def test_language_of_the_link_or_the_browser(site, link, browser, expected):
    reply = site.get(
        f"/dataset/{GAPS}{link}", headers={"Accept-Language": browser}
    )
    assert f'<html lang="{expected}">' in reply.text
    other = "en" if expected != "en" else "zh-TW"
    links = Reading(reply.text).links
    assert f"/dataset/{GAPS}?lang={other}" in links


def test_unknown_malformed_and_withdrawn_datasets_look_the_same(site):
    unknown = COMPLETE.replace("1", "9")
    assert site.get(f"/dataset/{COMPLETE.upper()}").status_code == 200
    entry = {"evidence": "manual", "observed_at": "2026-01-31T09:00:00Z"}
    site.withdrawn.write_bytes(eligibility.encode(1, {COMPLETE: entry}))
    pages = set()
    for name in (unknown, COMPLETE, "", "example-bay-water", "a/b", '"><b>'):
        reply = site.get(f"/dataset/{name}")
        assert reply.status_code == 404, name
        assert "<b>" not in reply.text
        assert reply.headers["cache-control"] == "no-store"
        # Only the link to the other language has the address.
        pages.add(re.sub(r'href="/dataset/[^"]*"', "", reply.text))
    assert len(pages) == 1
    assert "Dataset not found" in pages.pop()


@pytest.mark.parametrize(
    ("list_", "status"),
    [
        (
            eligibility.encode(
                1,
                {
                    COMPLETE: {
                        "evidence": "private",
                        "observed_at": "2026-01-31T09:00:00Z",
                    }
                },
            ),
            404,
        ),
        (b"{}", 503),
    ],
)
def test_a_withdrawal_during_the_check(site, monkeypatch, list_, status):
    read = dataset_check.sealed_bundle

    def withdraw(settings):
        site.withdrawn.write_bytes(list_)
        return read(settings)

    monkeypatch.setattr(dataset_check, "sealed_bundle", withdraw)
    reply = site.get(f"/dataset/{COMPLETE}")
    assert reply.status_code == status
    assert "範例灣" not in reply.text


def test_a_reply_that_contradicts_itself_shows_no_page(site):
    good = dataset_check.check_dataset(site.catalog, COMPLETE).model_dump()
    check = good["check"]
    few = {k: v for k, v in check["items"].items() if k != "tags"}
    replies = {
        200: good,
        404: {"status": "not_found", "check": None},
        # No page says that a dataset is missing if its check is there.
        "not found with a check": {**good, "status": "not_found"},
        "ok without a check": {"status": "ok", "check": None},
        "nine entries": {**good, "check": {**check, "items": few}},
        "another entry": {
            **good,
            "check": {
                **check,
                "items": {**few, "mood": check["items"]["tags"]},
            },
        },
    }
    for name, value in replies.items():
        body = json.dumps(value).encode()

        async def answer(scope, receive, send, body=body):
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": [(b"content-type", b"application/json")],
                }
            )
            await send({"type": "http.response.body", "body": body})

        site.server.app = answer
        reply = site.get(f"/dataset/{COMPLETE}")
        wanted = name if isinstance(name, int) else 503
        assert reply.status_code == wanted, name
        if wanted == 503:
            # A crash has this status, too, but not the page.
            assert "Not available right now" in reply.text, name


def test_a_dataset_without_files_needs_one_first(site):
    check = dataset_check.check_dataset(site.catalog, COMPLETE).check
    none = {"zh": "這個資料集沒有檔案。", "en": "This dataset has no files."}
    item = {"state": "missing", "words": none, "source": ""}
    check = DatasetCheck.model_validate(
        {
            **check.model_dump(),
            "score": 9,
            "items": {**check.model_dump()["items"], "formats": item},
            "missing": ["formats"],
            "file_count": 0,
            "tables": [],
        }
    )
    html = dataset_page._Page("zh-TW", "/dataset/x").check(check).decode()
    assert "<h2>先加上檔案</h2>" in html
    assert "這個資料集沒有檔案。補上後至少\u00a010\u00a0分。" in html
    assert "沒有填" not in html
    html = dataset_page._Page("en", "/dataset/x").check(check).decode()
    assert "<h2>Add a file first</h2>" in html


def test_problems_ask_to_come_back(site):
    site.withdrawn.write_text("{}")
    # An unreadable list may hide any dataset, so no ID gets an answer.
    for name in (COMPLETE, COMPLETE.replace("1", "9")):
        reply = site.get(f"/dataset/{name}?lang=zh-TW")
        assert reply.status_code == 503
        assert "請稍後再試" in reply.text
        assert "範例灣" not in reply.text
        assert reply.headers["retry-after"] == "2"

    async def older(scope, receive, send):
        """An API from before this page has no such address."""
        assert scope["path"] == "/v1/dataset"
        await send(
            {"type": "http.response.start", "status": 404, "headers": []}
        )
        await send({"type": "http.response.body", "body": b"{}"})

    async def gone(scope, receive, send):
        raise httpx.ConnectError("refused")

    for server in (older, gone):
        site.server.app = server
        assert site.get(f"/dataset/{COMPLETE}").status_code == 503
    # Without a valid ID there is nothing to ask the API.
    assert site.get("/dataset/x").status_code == 404


def test_the_gateway_may_send_the_language(site, tmp_path):
    secret = tmp_path / "edge-key"
    secret.write_text("d" * 64)
    secret.chmod(0o600)
    public = replace(
        site.settings,
        native_public_origin="https://public.example.test",
        edge_secret_file=secret,
    )
    headers = {
        "Host": "public.example.test",
        "X-Depositar-Edge-Key": "d" * 64,
        "Accept-Language": "en",
    }
    with ASGITestClient(website.create_app(public)) as client:
        path = f"{NATIVE_PUBLIC_PREFIX}/dataset/{COMPLETE}?lang=zh-TW"
        reply = client.get(path, headers=headers)
        assert reply.status_code == 200
        assert "說明完整度" in reply.text
        # The address of the visitor, without the prefix of the gateway.
        assert f"/dataset/{COMPLETE}?lang=en" in Reading(reply.text).links
        assert (
            client.get(
                f"{NATIVE_PUBLIC_PREFIX}/healthz?lang=en", headers=headers
            ).status_code
            == 400
        )
        headers.pop("X-Depositar-Edge-Key")
        assert client.get(path, headers=headers).status_code == 401


def test_another_site_shows_its_own_name(site, monkeypatch):
    other = replace(
        dataset_page.SITE,
        title="River <Library>",
        name={"zh": "河川資料庫", "en": "River <Data>"},
        address="https://ckan.example.test",
    )
    monkeypatch.setattr(dataset_page, "SITE", other)
    html = site.get(f"/dataset/{GAPS}?lang=en").text
    assert "River &lt;Library&gt;" in html
    assert "Open on River &lt;Data&gt;" in html
    assert "site-symbol" not in html
    page = Reading(html)
    assert other.address in page.links

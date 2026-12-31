"""Read the page of a dataset through the website and the search API."""

import asyncio
import json
import os
import re
from contextlib import closing
from dataclasses import replace
from functools import partial
from html import escape, unescape
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from depositarai import eligibility
from depositarai.api.conversation import app as api
from depositarai.api.conversation import dataset_check
from depositarai.api.conversation.wire.types import DatasetCheck, FoundFact
from depositarai.api.retrieval.index import condition_parts
from depositarai.catalog.resources import canonical_dataset_url
from depositarai.conditions import completeness, found_facts
from depositarai.http_server import request_audit
from depositarai.website_backend import app as website
from depositarai.website_backend import dataset_page, upstream
from depositarai.website_backend.origin import NATIVE_PUBLIC_PREFIX
from tests.support.asgi_client import ASGITestClient
from tests.support.dataset_fixtures import KEY, ConversationFixture
from tests.support.described_datasets import (
    COMPLETE,
    GAPS,
    LONG,
    RECORDS,
    DescribedDatasets,
)
from tests.support.private_files import private_text
from tests.support.web_support import SETTINGS

from .private_contract.fixtures import _validate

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
    """Return the class, the words and the spoken state of each entry."""
    rows = re.findall(
        r'<li class="(\w+)">\s*<span class="mark" role="img" '
        r'aria-label="(.*?)"></span>\s*<b>(.*?)</b>\s*'
        r'<span class="value">(.*?)</span></li>',
        html,
        re.S,
    )
    return {
        name: (state, unescape(value.replace("<br>", "")), spoken)
        for state, spoken, name, value in rows
    }


def headings(html):
    return re.findall(r"<h2>(.*?)</h2>", html)


@pytest.fixture
def site(tmp_path, monkeypatch):
    """Connect the website with an API that has the invented catalog."""
    key = private_text(tmp_path / "key", KEY)
    withdrawn = tmp_path / eligibility.FILE_NAME
    withdrawn.write_bytes(eligibility.encode(0, {}))
    answers = tmp_path / "answers"
    with closing(
        DescribedDatasets(eligibility_root=tmp_path, found_facts_root=answers)
    ) as catalog:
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
                answers=answers / found_facts.ANSWERS_FILE,
                answer=partial(catalog.answer, answers),
            )


@pytest.mark.parametrize(
    ("language", "names", "help_name"),
    [
        ("zh-TW", ["主選單", "關於本站"], "使用說明"),
        ("en", ["Main", "About this site"], "Help"),
    ],
)
def test_help_stands_in_the_header_before_the_language(
    site, language, names, help_name
):
    for name in (COMPLETE, "0"):
        html = site.get(f"/dataset/{name}?lang={language}").text
        regions = re.findall(
            r'<nav[^>]* ?aria-label="(.*?)">(.*?)</nav>', html, re.S
        )
        assert [region for region, _ in regions] == names
        menu, about = (Reading(part).links for _, part in regions)
        assert menu[0] == f"/?lang={language}"
        assert menu[1] == f"/help?lang={language}"
        assert menu[2].startswith("/dataset/")
        assert about[0] == f"/privacy?lang={language}"
        assert html.count(f">{help_name}</a>") == 1


def test_a_complete_description(site):
    reply = site.get(f"/dataset/{COMPLETE}?lang=zh-TW")
    assert reply.status_code == 200
    html = reply.text
    assert '<html lang="zh-Hant-TW">' in html
    assert '<meta name="robots" content="noindex">' in html
    assert "<strong>10</strong> / 10" in html
    assert "最後更新 2026-03-04" in html
    assert canonical_dataset_url("example-bay-water") in Reading(html).links
    assert "評分規則第 2 版" in html.replace("\u00a0", " ")
    assert "已填寫 10 項。" in html.replace("\u00a0", " ")
    # The entry has the name of the publisher, so nothing repeats it.
    assert html.count("範例海洋研究室") == 1
    assert headings(html) == [
        *("主題與範圍", "內容與來源", "授權與格式", "檔案欄位"),
    ]
    found = entries(html)
    assert list(found) == [
        *("描述", "關鍵字", "資料期間", "地區"),
        *("語言", "資料類型", "製作過程", "發布單位或作者"),
        *("授權", "檔案格式"),
    ]
    assert {(state, spoken) for state, _, spoken in found.values()} == {
        ("stated", "已填寫")
    }
    assert found["資料期間"][1] == "2021-01-04 到 2023-12-25"
    assert found["資料類型"][1] == "結構化資料"
    assert found["發布單位或作者"][1] == "範例海洋研究室"
    assert found["授權"][1] == "CC BY 4.0"
    assert found["關鍵字"][1].endswith("等 5 個")
    # Two files have the same columns. The page doesn't mention the picture.
    assert "<h3>2021-2022.csv、2023.csv</h3>" in html
    assert "<p>日期、測站、水溫、鹽度、溶氧量</p>" in html
    assert "1 個檔案" not in html
    assert "bay@" not in html and "email" not in html
    assert "嘉義" in found["地區"][1]


@pytest.mark.parametrize(
    ("language", "missing", "author", "period", "legend"),
    [
        (
            "en",
            "Not given",
            "Author: 陳範例",
            "2023 (read from the title, possibly the period of the project)",
            "2 given, 5 missing, 3 found by this site (unconfirmed, half a "
            "point each).",
        ),
        (
            "zh-TW",
            "未填寫",
            "作者：陳範例",
            "2023（由標題判讀，可能為計畫年份）",
            "已填寫 2 項，缺少 5 項，本站判讀 3 項（發布者未確認，"
            "各計 0.5 分）。",
        ),
    ],
)
def test_a_missing_entry_has_no_remark(
    site, language, missing, author, period, legend
):
    html = site.get(f"/dataset/{GAPS}?lang={language}").text
    assert "<strong>3.5</strong> / 10" in html
    assert f"<p>{legend}</p>" in html.replace("\u00a0", " ")
    # A phone needs breaks inside it, but none between a number and its word.
    kept = {"en": "3\u00a0found by this", "zh-TW": "判讀\u00a03\u00a0項（"}
    assert kept[language] in html
    rows = {
        key: entries(html)[name[language != "zh-TW"]]
        for key, name in dataset_page.ENTRY_NAMES.items()
    }
    gaps = "notes", "tags", "data_type", "process", "licence"
    assert {rows[key][:2] for key in gaps} == {("missing", missing)}
    # The number and the address after the name of the author stay out.
    assert html.count("陳範例") == 1
    assert rows["publisher"][:2] == ("stated", author)
    assert "example.org" not in html and "0912" not in html
    # The counts say it for all three.
    assert len(re.findall("未確認|confirmed", html)) == 1
    assert rows["time"][:2] == ("read", period)
    # Nothing follows the columns, and nobody gets advice.
    assert len(headings(html)) == 4


def test_what_the_site_read_itself_says_where(site):
    html = site.get(f"/dataset/{GAPS}?lang=en").text
    found = entries(html)
    assert found["Language"] == (
        "read",
        "Chinese (read from the text of the record)",
        "Found by this site",
    )
    assert found["Place"][1].endswith(" (read from the files)")
    assert "This row looks like data" in html
    assert "first row" not in html
    assert ", 120.4512, " in html
    html = site.get(f"/dataset/{GAPS}?lang=zh-TW").text
    found = entries(html)
    assert found["語言"][1] == "中文（由資料集文字判讀）"
    assert found["地區"][1].endswith("（由檔案判讀）")


def test_a_link_to_another_site_opens_in_a_new_tab(site):
    for path in (COMPLETE, COMPLETE.replace("1", "9")):
        html = site.get(f"/dataset/{path}?lang=en").text
        # The server sends /source on to the repository.
        away = r'<a (href="(?:https?:|/source")[^>]+)>(.*?)</a>'
        links = re.findall(away, html, re.S)
        assert len(links) == (4 if path == COMPLETE else 2)
        for attributes, text in links:
            assert 'target="_blank" rel="noopener noreferrer"' in attributes
            assert text.endswith('<span aria-hidden="true">↗</span>')
        # A page of this site stays in the tab.
        assert "target=" not in "".join(
            re.findall(r'<a href="/(?!source")[^>]+>|<a class[^>]+>', html)
        )


def test_unconfirmed_year_agrees_with_the_title_on_the_dataset_page():
    with closing(DescribedDatasets()) as catalog:
        bundle = catalog.bundle
        query = {"time": {"start": "2024", "end": "2024"}}
        row = bundle.condition_metadata[GAPS]
        assert condition_parts(GAPS, row, query, None)["time"] == "unknown"
        check = dataset_check._check(bundle, GAPS)
        assert check is not None
        page = dataset_page._Page("en", "/dataset/x")
        html = page.check(check).decode()
    assert entries(html)["Period"] == (
        "read",
        "2023 (read from the title, possibly the period of the project)",
        "Found by this site",
    )


@pytest.mark.parametrize("language", ["en", "zh-TW"])
def test_a_dataset_without_a_date_has_no_line_for_it(language):
    record = {**RECORDS[0], "metadata_modified": ""}
    with closing(DescribedDatasets(records=[record], files={})) as catalog:
        check = dataset_check._check(catalog.bundle, COMPLETE)
    assert check is not None
    html = dataset_page._Page(language, "/").check(check).decode()
    [line] = re.findall(r'<p class="meta">(.*?)</p>', html, re.S)
    assert line.startswith("<a ") and "·" not in line


def test_texts_of_the_catalog_are_escaped_and_cut(site):
    html = site.get(f"/dataset/{LONG}?lang=en").text
    assert "&quot;unverified&quot;" in html
    assert "Weather &amp; Climate Group" in html
    # It ends after a whole word.
    assert entries(html)["Description"][1].endswith(" means that…")
    # The page has two of the ten files, and doesn't mention the others.
    assert html.count("<h3>") == 2
    assert "No columns" not in html and " 8 " not in html
    assert '<h1 class="long">' in html
    assert ", observer, " in html or ", observer</p>" in html
    assert "remarks" not in html
    assert "Scoring rules, version 2" in html.replace("\u00a0", " ")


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
        {
            **item,
            "state": "missing",
            "source": "",
            "found": {"quote": bad, "place": "file_text", "file": bad},
        },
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
    for key, value in check.model_dump()["items"].items():
        assert ("found" in value) == (check.items[key].found is not None)
    for language in ("zh-TW", "en"):
        page = dataset_page._Page(language, f"/dataset/{bad}")
        html = page.check(check).decode()
        assert "<script" not in html
        assert html.count(escape(bad)) > 15
        assert "%3Cscript%3E%22%26?lang=" in html
        assert f"<title>{escape(bad)} · " in html
        assert f'<a href="{escape(bad)}" target="_blank" ' in html
        if language == "en":
            assert "1 column name shown" in html


def test_the_page_needs_no_script_and_has_its_styles(site):
    reply = site.get(f"/dataset/{LONG}")
    page = Reading(reply.text)
    assert not {"script", "img", "form", "style"} & set(page.tags)
    assert "set-cookie" not in reply.headers
    assert reply.headers["cache-control"] == "no-store"
    assert "script-src 'self'" in reply.headers["content-security-policy"]
    assert "site-symbol" in page.classes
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
    assert site.get(f"/dataset/{COMPLETE}").status_code == 200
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
    read = dataset_check.completeness

    def withdraw(*args):
        result = read(*args)
        site.withdrawn.write_bytes(list_)
        return result

    monkeypatch.setattr(dataset_check, "completeness", withdraw)
    reply = site.get(f"/dataset/{COMPLETE}")
    assert reply.status_code == status
    assert "範例灣" not in reply.text
    if status == 503:
        assert "Not available right now" in reply.text
        result = dataset_check.check_dataset(site.catalog, COMPLETE)
        assert result.status == "unavailable"


def test_the_audit_uses_the_route_and_not_the_id(site, monkeypatch):
    routes = []

    def record(logger, level, fields):
        if fields.get("event") == "request":
            routes.append(fields["route"])

    monkeypatch.setattr(request_audit, "_write", record)
    assert site.get("/dataset/example").status_code == 404
    assert site.get("/catalogue").status_code == 404
    assert routes == ["static", "other"]


def test_title_and_publisher_do_not_show_a_phone_number(site, monkeypatch):
    bundle = dataset_check.sealed_bundle(site.catalog)
    doc = bundle.by_id[COMPLETE]
    phone = "02-1234-5678"
    record = {**doc, "title": f"Rain {phone}", "organization_title": phone}
    catalog = replace(bundle, documents=(record,))
    monkeypatch.setattr(dataset_check, "sealed_bundle", lambda _: catalog)
    reply = site.get(f"/dataset/{COMPLETE}?lang=en")
    assert reply.status_code == 200
    assert "<h1>Rain</h1>" in reply.text
    assert entries(reply.text)["Organization or author"][:2] == (
        "missing",
        "Not given",
    )
    assert phone not in reply.text


def test_page_reply_and_citation_name_the_same_author(site):
    bundle = dataset_check.sealed_bundle(site.catalog)
    check = dataset_check.check_dataset(site.catalog, GAPS).check
    assert bundle.display[GAPS]["citation"]["author"] == "陳範例"
    assert check.items["publisher"].words.zh == "作者：陳範例"


def test_only_the_whole_lowercase_id_reaches_the_checker(site, monkeypatch):
    identifier = "abcdef12-0000-4000-8000-000000000001"
    seen = []

    def check(settings, dataset_id, found):
        seen.append(dataset_id)
        return dataset_check.check_dataset(settings, dataset_id, found=found)

    monkeypatch.setattr(api, "check_dataset", check)
    for suffix in ("", "/other", "0"):
        reply = site.get(f"/dataset/{identifier.upper()}{suffix}")
        assert reply.status_code == 404
    assert seen == [identifier]


def test_the_page_reserves_connections_for_searches(site, monkeypatch):
    entered = asyncio.Event()
    release = asyncio.Event()
    waiting = 0

    async def wait(self, identifier):
        nonlocal waiting
        waiting += 1
        if waiting == 4:
            entered.set()
        if waiting <= 4:
            await release.wait()

    monkeypatch.setattr(upstream.Upstream, "dataset", wait)

    async def visit():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(website.create_app(site.settings)),
            base_url="http://testserver",
        ) as client:
            path = f"/dataset/{COMPLETE}"
            tasks = [asyncio.create_task(client.get(path)) for _ in range(4)]
            try:
                await entered.wait()
                fifth = await client.get(path)
            finally:
                release.set()
                replies = await asyncio.gather(*tasks)
            assert [r.status_code for r in replies] == [404] * 4
            assert fifth.status_code == 503
            assert fifth.headers["retry-after"] == "2"
            assert "Not available right now" in fifth.text
            assert (await client.get(path)).status_code == 404

    asyncio.run(visit())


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


def test_a_dataset_without_files_has_no_part_about_columns(site):
    data = dataset_check.check_dataset(site.catalog, COMPLETE).model_dump()
    data = data["check"]
    words = completeness._NO_FILES._asdict()
    data["items"]["formats"] = {"state": "missing", "words": words}
    data["items"]["formats"]["source"] = ""
    data.update(score=9, missing=["formats"], file_count=0, tables=[])
    check = DatasetCheck.model_validate(data)
    html = dataset_page._Page("zh-TW", "/dataset/x").check(check).decode()
    assert entries(html)["檔案格式"][:2] == ("missing", "資料集沒有檔案")
    assert headings(html) == ["主題與範圍", "內容與來源", "授權與格式"]
    html = dataset_page._Page("en", "/dataset/x").check(check).decode()
    assert entries(html)["File format"][1] == "The dataset has no files"
    assert "<h3>" not in html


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
        public_origin="https://public.example.test",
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
        assert "完整度說明" in reply.text
        # The address of the visitor, without the prefix of the gateway.
        assert f"/dataset/{COMPLETE}?lang=en" in Reading(reply.text).links
        duplicate = [*headers.items(), ("Host", headers["Host"])]
        assert client.get(path, headers=duplicate).status_code == 400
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
    assert "River <Library>" not in html
    assert "Open on River &lt;Data&gt;" in html
    assert "site-symbol" not in html
    assert "Open on River <Data>" not in html
    page = Reading(html)
    assert other.address in page.links
    zh = site.get(f"/dataset/{GAPS}?lang=zh-TW").text
    assert "在 河川資料庫 開啟" in zh
    assert any("/zh-TW/using-search/" in link for link in Reading(zh).links)


def test_a_single_unnamed_file_and_unknown_width(site):
    check = dataset_check.check_dataset(site.catalog, COMPLETE).check
    data = check.model_dump()
    data["title"] = "A" * 60
    data["tables"] = [
        {"files": [""], "columns": ["site"], "count": 1, "named": True},
        {"files": ["wide"], "columns": ["date"], "count": 9, "named": True},
        {"files": ["old"], "columns": ["rain"], "count": None, "named": True},
    ]
    page = dataset_page._Page("en", "/dataset/x")
    html = page.check(DatasetCheck.model_validate(data)).decode()
    assert "<h1>" in html
    data["title"] += "A"
    long = page.check(DatasetCheck.model_validate(data)).decode()
    assert '<h1 class="long">' in long
    assert "<h3>Unnamed file</h3>" in html
    assert "<p>site</p>" in html
    assert "<p>date, …</p>" in html
    assert "<p>1 column name shown</p><p>rain</p>" in html
    old = dataset_page._Page("zh-TW", "/dataset/x")
    zh = old.check(DatasetCheck.model_validate(data)).decode()
    assert "<p>顯示 1 個欄名</p><p>rain</p>" in zh


def test_an_unreadable_period_says_so(site):
    check = dataset_check.check_dataset(site.catalog, COMPLETE).check
    data = check.model_dump()
    data["items"]["time"] = {
        "state": "unreadable",
        "words": {"zh": "", "en": ""},
        "source": "",
    }
    data.update(score=9, missing=["time"])
    page = dataset_page._Page("en", "/dataset/x")
    html = page.check(DatasetCheck.model_validate(data)).decode()
    assert entries(html)["Period"][:2] == ("unreadable", "Can't be read")
    assert "<p>9 given, 1 missing.</p>" in html.replace("\u00a0", " ")


FOUND = {
    LONG: {
        "place": "The Northern Pass and the Southern Valley",
        "process": "The northern station stands on Example Peak",
    }
}


@pytest.mark.parametrize(
    ("language", "row", "note"),
    [
        (
            "en",
            "Not given\nAI found this in the title: “the northern pass and "
            "the southern valley”",
            "Sentences that AI found don't count towards the score, and AI "
            "can be wrong.",
        ),
        (
            "zh-TW",
            "未填寫\nAI 於標題中找到：「the northern pass and the southern "
            "valley」",
            "AI 找到的句子不計分，且可能有誤。",
        ),
    ],
)
def test_ai_found_a_missing_entry_in_the_record(site, language, row, note):
    path = f"/dataset/{LONG}?lang={language}"
    before = site.get(path).text
    assert note not in before
    site.answer(FOUND)
    html = site.get(path).text
    name = {"en": "Place", "zh-TW": "地區"}[language]
    old, new = entries(before), entries(html)
    # The model invented the other sentence, so its row stays as it was.
    assert {key for key in new if new[key] != old[key]} == {name}
    assert new[name] == ("missing", row, old[name][2])
    assert html.count(note) == 1
    # The score and the counts stay, too.
    for part in ("number", "strip"):
        [was, now] = (
            re.findall(rf'class="{part}".*?</', text, re.S)
            for text in (before, html)
        )
        assert was == now


@pytest.mark.parametrize(
    "answers",
    [None, "", "{", "[]", '{"a": 1}', '{"a": {"process": 1}}', "[" * 9999],
    ids=["none", "empty", "cut", "list", "number", "numbers", "deep"],
)
def test_without_a_right_file_the_page_has_no_sentence(site, answers):
    path = f"/dataset/{LONG}?lang=en"
    before = site.get(path).text
    if answers is not None:
        site.answer({})
        site.answers.write_text(answers)
    assert site.get(path).text == before


def test_a_damaged_row_does_not_hide_the_others(site):
    path = f"/dataset/{LONG}?lang=en"
    site.answer(FOUND)
    right = site.get(path).text
    assert "AI found" in right
    rows = json.loads(site.answers.read_text())
    for damaged in (5, None, {"process": 1}):
        site.answers.write_text(json.dumps({"a": damaged, **rows}))
        assert site.get(path).text == right


def test_a_file_that_is_too_long_is_not_read(site, monkeypatch):
    path = f"/dataset/{LONG}?lang=en"
    before = site.get(path).text
    site.answer(FOUND)
    text = site.answers.read_text()
    monkeypatch.setattr(found_facts, "MAX_ANSWERS_BYTES", len(text))
    assert "AI found" in site.get(path).text
    site.answers.write_text(text + " ")
    assert site.get(path).text == before


def test_the_answers_are_read_again_only_after_a_change(site, monkeypatch):
    path = f"/dataset/{LONG}?lang=en"
    before = site.get(path).text
    site.answer(FOUND)
    read = Mock(wraps=found_facts.strict_json)
    monkeypatch.setattr(found_facts, "strict_json", read)
    right = site.get(path).text
    assert "AI found" in right
    assert site.get(path).text == right
    assert read.call_count == 1
    good = site.answers.read_text()
    # The next file has the same size and the same time.
    time = site.answers.stat().st_mtime_ns
    for number, text, page in (
        (2, "{" * len(good), before),
        (3, good, right),
    ):
        new = site.answers.with_name("new")
        new.write_text(text)
        os.utime(new, ns=(time, time))
        new.replace(site.answers)
        for _ in range(2):
            assert site.get(path).text == page
        assert read.call_count == number
    site.answers.unlink()
    assert site.get(path).text == before


def test_each_of_the_five_entries_can_have_a_sentence(tmp_path):
    sentences = {
        "time": "Counted in the first spring",
        "place": "The nests are at the northern shore",
        "process": "A team counted them twice",
        "licence": "Anyone may use the data",
        "publisher": "The reed group collected the data",
    }
    record = {
        **RECORDS[1],
        "title": "Nests",
        "author": "",
        "notes": ". ".join(sentences.values()),
        "isopen": True,
    }
    folder = tmp_path / "answers"
    with closing(
        DescribedDatasets([record], {}, found_facts_root=folder)
    ) as catalog:
        catalog.answer(folder, {GAPS: sentences})
        check = dataset_check.check_dataset(
            catalog.settings, GAPS, found=True
        ).check
    for language, words in (("en", "“{}”"), ("zh-TW", "「{}」")):
        page = dataset_page._Page(language, "/dataset/x")
        html = page.check(check).decode()
        assert ("AI can be wrong" if language == "en" else "可能有誤") in html
        rows = entries(html)
        for key, sentence in sentences.items():
            row = rows[page.of(dataset_page.ENTRY_NAMES[key])][1]
            assert "AI " in row, key
            assert row.endswith(words.format(sentence)), key
    # This entry has words of its own, and they stay.
    assert rows["授權"][1].startswith("僅標示為開放，未註明授權")


def test_an_old_sentence_is_never_shown(site, monkeypatch):
    path = f"/dataset/{LONG}?lang=en"
    before = site.get(path).text
    site.answer(FOUND)
    assert "AI found" in site.get(path).text
    with monkeypatch.context() as patch:
        # A passage of another model counts no longer.
        patch.setattr(found_facts, "MODEL_SHA", "a" * 64)
        assert site.get(path).text == before
    with monkeypatch.context() as patch:
        # The model that answers visitors has no part in this.
        patch.setenv("SEARCH_API_ANSWER_MODEL", "other/model")
        assert "AI found" in site.get(path).text
    bundle = dataset_check.sealed_bundle(site.catalog)
    documents = [
        {**row, "notes": row["notes"] + " Changed."}
        for row in bundle.documents
    ]
    changed = replace(bundle, documents=tuple(documents))
    with monkeypatch.context() as patch:
        patch.setattr(dataset_check, "sealed_bundle", lambda _: changed)
        assert "AI found" not in site.get(path).text
    entry = {"evidence": "manual", "observed_at": "2026-01-31T09:00:00Z"}
    site.withdrawn.write_bytes(eligibility.encode(1, {LONG: entry}))
    reply = site.get(path)
    assert reply.status_code == 404
    assert "ten minutes" not in reply.text


@pytest.mark.parametrize("version", [None, "40", "41"])
def test_an_older_website_gets_no_new_field(site, version, monkeypatch):
    site.answer(FOUND)
    read = Mock(wraps=found_facts.read_answers)
    monkeypatch.setattr(dataset_check, "read_answers", read)
    headers = {"Authorization": f"Bearer {KEY}"}
    if version:
        headers["X-Depositar-Turn-Contract"] = version
    with ASGITestClient(site.server.app) as client:
        reply = client.post(
            "/v1/dataset", json={"dataset_id": LONG}, headers=headers
        )
    items = reply.json()["check"]["items"]
    # The website of contract 40 refuses every other field.
    known = {"state", "words", "source"}
    more = {key for key, item in items.items() if item.keys() - known}
    assert more == ({"place"} if version == "41" else set())
    assert read.called == (version == "41")
    _validate(41, "DatasetReply", reply.json())


@pytest.mark.parametrize(
    ("place", "file", "zh", "en"),
    [
        ("title", "", "標題", "the title"),
        ("notes", "", "描述", "the description"),
        ("remarks", "", "備註", "the remarks"),
        ("process", "", "製作過程", "the method"),
        ("keywords", "", "關鍵字", "the keywords"),
        ("file_name", "", "檔名", "a file name"),
        (
            "file_description",
            "a.pdf",
            "檔案「a.pdf」的說明",
            "the description of the file “a.pdf”",
        ),
        ("file_text", "a.pdf", "檔案「a.pdf」", "the file “a.pdf”"),
        ("file_text", "", "未命名檔案", "an unnamed file"),
    ],
)
def test_the_row_names_the_place_of_the_sentence(place, file, zh, en):
    found = FoundFact(quote="x", place=place, file=file)
    for language, words in (
        ("zh-TW", f"AI 於{zh}中找到：「x」"),
        ("en", f"AI found this in {en}: “x”"),
    ):
        page = dataset_page._Page(language, "/dataset/x")
        assert page._sentence(found) == words

"""Follow the public links without a browser or a real catalog."""

import asyncio
import base64
import gzip
import hashlib
import json
import os
import re
import sqlite3
from contextlib import closing
from dataclasses import replace
from html.parser import HTMLParser
from pathlib import Path
from urllib.robotparser import RobotFileParser

import pytest
from django.test import RequestFactory
from rest_framework.request import Request

from depositarai import site
from depositarai.operations.deployment.refresh import export as refresh_export
from depositarai.website_backend import app, catalog_page
from tests.support.asgi_client import ASGITestClient
from tests.support.catalog_export import package, rows, write
from tests.support.web_support import SETTINGS, FakeUpstream

ROOT = Path(__file__).resolve().parents[2]
NGINX = ROOT / "deploy/config/web-nginx"
ARCHIVE = "/catalog.sqlite.gz"
GUIDE = "/skills/ckan-catalog/SKILL.md"
PROGRAM = "/skills/ckan-catalog/catalog.py"


class Links(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.links = []
        self.in_noscript = False
        self.text = []
        self.canonical = []
        self.preview = {}
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        if tag == "noscript":
            self.in_noscript = True
        if self.in_noscript:
            return
        fields = dict(attrs)
        if tag == "a":
            self.links.append(fields["href"])
        if tag == "link" and fields.get("rel") == "canonical":
            self.canonical.append(fields["href"])
        if tag == "meta" and "property" in fields:
            self.preview[fields["property"]] = fields["content"]

    def handle_endtag(self, tag):
        if tag == "noscript":
            self.in_noscript = False

    def handle_data(self, data):
        if not self.in_noscript:
            self.text.append(data)


def home(download):
    """Apply the static nginx substitution to the actual entry document."""
    config = (NGINX / "website-static.conf").read_text()
    html = (ROOT / "web/index.html").read_text()
    [marker] = re.findall(r"sub_filter '([^']+)' \$catalog_link;", config)
    assert html.count(marker) == 1
    [path, link] = re.search(
        r"if \(-f (/download/[^)]+)\) \{\s*"
        r"set \$catalog_link '([^']+)';",
        config,
    ).groups()
    assert path == "/download" + ARCHIVE
    assert 'set $catalog_link "";' in config
    html = html.replace("<!-- source-catalog -->", site.BUILT_IN.address)
    return html.replace(marker, link if download.is_file() else "")


def request(settings, path):
    view = app.catalog_view(settings)()
    incoming = Request(RequestFactory().get(path))
    return asyncio.run(view.get(incoming))


def test_from_home_to_a_csv_count(tmp_path, monkeypatch):
    monkeypatch.setattr(site, "SITE", site.BUILT_IN)
    archive = tmp_path / ARCHIVE[1:]
    database = write(
        tmp_path,
        package(
            1,
            resources=[
                {"id": "a", "format": "CSV"},
                {"id": "b", "format": "csv"},
            ],
        ),
        package(2, resources=[{"id": "c", "format": "text/csv"}]),
        package(3, resources=[{"id": "d", "format": "PDF"}]),
    )
    refresh_export._compress(database, archive).replace(archive)
    monkeypatch.setattr(catalog_page, "FILE", archive)
    entry = Links(home(archive))
    page = "/catalog"
    assert {site.SITE.address, page} == {url for url in entry.links if url}
    assert "offline" in " ".join(entry.text)
    assert "離線" in " ".join(entry.text)
    response = request(SETTINGS, page)
    assert response.status_code == 200
    html = response.content.decode()
    page_links = Links(html)
    assert {ARCHIVE, GUIDE, PROGRAM, "/", site.SITE.address} <= set(
        page_links.links
    )
    assert page_links.preview["og:image"] == (
        SETTINGS.origin + "/social-preview.png"
    )
    [query] = re.findall(r"<code>(SELECT .*?)</code>", html)
    database.write_bytes(gzip.decompress(archive.read_bytes()))
    assert rows(database, query) == [(2,)]
    assert "2 個資料集" in html and "2 datasets" in html
    archive.unlink()
    entry = Links(home(archive))
    assert page not in entry.links
    assert site.SITE.address in entry.links
    assert "offline" not in " ".join(entry.text)
    assert "離線" not in " ".join(entry.text)
    missing = request(SETTINGS, page)
    assert missing.status_code == 404
    assert "Keep your copy and try again tomorrow." in missing.content.decode()
    assert "請保留現有的檔案，隔日再試。" in missing.content.decode()


def test_disabled_even_with_a_leftover_file(tmp_path, monkeypatch):
    archive = tmp_path / ARCHIVE[1:]
    archive.write_bytes(gzip.compress(b"data", mtime=1))
    monkeypatch.setattr(catalog_page, "FILE", archive)
    settings = replace(
        SETTINGS, features={"features": {"catalog_file": False}}
    )
    assert request(settings, "/catalog").status_code == 404


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"\x1f\x8b",
        gzip.compress(b"data", mtime=0),
        gzip.compress(b"data", mtime=1)[:10] + b"\xff",
    ],
)
def test_a_catalog_needs_a_readable_file_with_a_date(
    tmp_path, monkeypatch, data
):
    archive = tmp_path / ARCHIVE[1:]
    archive.write_bytes(data)
    monkeypatch.setattr(catalog_page, "FILE", archive)
    assert request(SETTINGS, "/catalog").status_code == 404


def test_site_and_hash(tmp_path, monkeypatch):
    archive = tmp_path / ARCHIVE[1:]
    database = write(tmp_path, package(1))
    with closing(sqlite3.connect(database)) as db, db:
        db.execute(
            "UPDATE site SET value = ? WHERE key = 'built'",
            ("2025-02-03T23:59:59+00:00",),
        )
    refresh_export._compress(database, archive).replace(archive)
    size = archive.stat().st_size
    os.utime(archive, (0, 0))
    monkeypatch.setattr(catalog_page, "FILE", archive)
    source = replace(
        site.SITE,
        name={"zh": "河川", "en": 'Rivers </script><img> & "Co"'},
        address="https://ckan.example.test/data",
        title="Library",
    )
    monkeypatch.setattr(site, "SITE", source)
    with ASGITestClient(app.create_app(SETTINGS, FakeUpstream())) as client:
        response = client.get("/catalog")
    html = response.content.decode()
    page = Links(html)
    assert page.canonical == [SETTINGS.origin + "/catalog"]
    assert page.preview["og:url"] == page.canonical[0]
    assert page.preview["og:type"] == "website"
    assert source.name["en"] in page.preview["og:title"]
    assert "SQLite" in page.preview["og:description"]
    assert "og:image" not in page.preview
    assert {"/", source.address} <= set(page.links)
    assert "<img>" not in html
    assert html.count("</script>") == 1
    assert "河川" in html and "Rivers &lt;/script&gt;" in html
    assert "depositar" not in html
    assert f"{size:,} 位元組 / bytes" in html
    assert "File built" in html and "檔案建立日期" in html
    assert "<time>2025-02-03</time> UTC" in html
    assert "Version 2" in html and "第 2 版" in html
    assert "Keep your copy and try again tomorrow." in html
    [script] = re.findall(
        r'<script type="application/ld\+json">(.*?)</script>', html, re.S
    )
    data = json.loads(script)
    assert data["url"] == page.canonical[0]
    assert data["@type"] == "Dataset"
    assert data["dateModified"] == "2025-02-03"
    assert data["distribution"]["contentSize"] == f"{size} bytes"
    assert data["isBasedOn"] == source.address
    assert data["publisher"]["name"] == source.title
    assert data["distribution"]["contentUrl"] == SETTINGS.origin + ARCHIVE
    assert data["distribution"]["encodingFormat"] == "application/gzip"
    raw = hashlib.sha256(script.encode()).digest()
    digest = base64.b64encode(raw).decode()
    policy = response.headers["content-security-policy"]
    assert f"script-src 'sha256-{digest}'" in policy
    assert "unsafe-inline" not in policy
    for path in (NGINX / "http.conf", ROOT / "deploy/edge-tls/http.conf"):
        config = path.read_text()
        [pattern] = re.findall(r'"~(\^/catalog:.*?\$)"', config)
        assert re.fullmatch(pattern, "/catalog:" + policy)[1] == digest
        assert not re.fullmatch(pattern, "/:" + policy)
        assert not re.fullmatch(
            pattern, "/catalog:" + policy.replace(digest, "bad")
        )
        if path.parent == NGINX:
            config = (NGINX / "website-server.conf").read_text()
        assert "script-src $page_scripts;" in config


@pytest.mark.parametrize(
    ("path", "mime"), [(GUIDE, "text/markdown"), (PROGRAM, "text/plain")]
)
def test_skill_is_shipped_and_guarded(path, mime):
    docker = ROOT / "deploy/docker/web-nginx"
    assert "!" + path[1:] in (docker / "Dockerfile.dockerignore").read_text()
    assert (
        f"COPY {path[1:]} /app/web-dist{path}"
        in (docker / "Dockerfile").read_text()
    )
    static = (NGINX / "website-static.conf").read_text()
    block = static.split(f"location = {path} {{")[1].split("\n}")[0]
    assert "if (!-f /download/catalog.sqlite.gz) { return 404; }" in block
    assert f"default_type {mime};" in block
    assert (ROOT / path[1:]).is_file()
    assert path in (ROOT / "web/src/help/facts.ts").read_text()


def test_download_limits_match_the_public_entry(tmp_path, monkeypatch):
    archive = tmp_path / ARCHIVE[1:]
    refresh_export._compress(write(tmp_path, package(1)), archive).replace(
        archive
    )
    monkeypatch.setattr(catalog_page, "FILE", archive)
    html = request(SETTINGS, "/catalog").content.decode()
    entry = ROOT / "deploy/config/public-entry/antibot/nginx.conf.template"
    config = entry.read_text()
    block = config.split(f"location = {ARCHIVE} {{")[1].split("\n        }")[0]
    [rate] = re.findall(r"zone=catalog_ip:\S+ rate=(\d+)r/m;", config)
    [burst] = re.findall(r"zone=catalog_ip burst=(\d+)", block)
    [per_ip] = re.findall(r"limit_conn catalog_downloads_ip (\d+);", block)
    assert f"{rate} requests per minute" in html
    assert f"{burst} extra at once" in html
    assert f"{per_ip} at a time" in html
    assert f"每分鐘 {rate} 次" in html
    assert f"一次可多送 {burst} 次" in html
    assert f"同時只能下載 {per_ip} 份" in html


def test_nginx_routes_the_page_through_the_website():
    for name, prefix in (
        ("website-private.conf", ""),
        ("public-website.conf", "/_depositar_public/v1"),
    ):
        config = (NGINX / name).read_text()
        assert "location = /catalog {" in config
        assert f"proxy_pass http://website{prefix}/catalog;" in config
    # The site name can contain the address used in the static HTML.
    # Rewriting the JSON-LD would invalidate its hash.
    assert "sub_filter" not in (NGINX / "website-server.conf").read_text()


def test_robots_for_a_reader_and_crawlers():
    rules = RobotFileParser()
    rules.parse((ROOT / "web/public/robots.txt").read_text().splitlines())
    for path in ("/catalog", GUIDE, PROGRAM, ARCHIVE):
        assert rules.can_fetch("ChatGPT-User", path)
        bots = (
            "GPTBot",
            "ClaudeBot",
            "CCBot",
            "Google-Extended",
            "Bytespider",
        )
        for bot in bots:
            assert not rules.can_fetch(bot, path)

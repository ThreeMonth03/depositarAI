"""The title, logo, language and examples that a site gives its page."""

import re
import shutil
from base64 import b64encode
from hashlib import sha256
from html import unescape
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit
from xml.etree import ElementTree

import pytest

from depositarai.operations.deployment import front_proxy_config
from depositarai.operations.deployment.release import settings
from tests.support.png import make_png


def test_locations_with_substitutions_include_page_settings():
    config = Path("deploy/config/web-nginx/website-static.conf").read_text()
    locations = re.split(r"^location ", config, flags=re.M)[1:]
    for location in locations:
        if location.startswith("= /opensearch.xml "):
            assert "page-*.conf" not in location
        elif "sub_filter " in location:
            assert "include /etc/nginx/k3s/page-*.conf;" in location
    assert "location = /help { rewrite ^ /index.html last; }" in config
    assert "location = /privacy { rewrite ^ /index.html last; }" in config
    assert config.index('set $catalog_link "";') < config.index(
        "if (-f /download"
    )


def test_each_setting_has_its_own_nginx_parameter(site, capsys):
    page = {
        "language": "en",
        "examples": [{"zh": "水" * 150, "en": "x" * 300}] * 3,
        "help_lines": [{"name": "a" * 80, "number": "112"}] * 6,
    }
    items, values, _ = site[0](capsys, page=page)
    key = values["inputs"]["gatewaySettings"]
    text = items[key]["data"]["page-settings.conf"]
    assert len(text.encode()) > 4096
    assert all(len(part.encode()) < 4096 for part in text.splitlines())
    html = Path("web/index.html").read_text()
    for marker in re.findall(r"sub_filter '(<!-- site:.*? -->)'", text):
        assert html.count(marker) == 1
    assert text.count("<!-- site:examples.") == 6
    assert text.count("<!-- site:help_lines.") == 18


def test_a_single_oversized_value_names_its_limit(site, capsys):
    with pytest.raises(ValueError, match=r"operator.security.*characters"):
        site[0](
            capsys, operator={"security": "https://example.org/" + "a" * 4096}
        )


@pytest.mark.parametrize(
    ("page", "language", "title"),
    [
        ({}, "zh-TW", "depositar AI"),
        (
            {"language": "en", "title": "A & B <Library> '$1' \\ 文獻"},
            "en",
            "A & B <Library> '$1' \\ 文獻",
        ),
    ],
)
def test_address_bar_fills_only_the_fragment(
    site, capsys, page, language, title
):
    items, values, _ = site[0](capsys, page=page)
    key = values["inputs"]["gatewaySettings"]
    config = Path("deploy/config/web-nginx/website-static.conf").read_text()
    location = config.split("location = /opensearch.xml {")[1].split("\n}")[0]
    assert "alias /etc/nginx/k3s/opensearch.xml;" in location
    assert "default_type application/opensearchdescription+xml;" in location
    html = Path("web/index.html").read_text()
    home = config.split("location / {")[1]
    assert "include /etc/nginx/k3s/page-*.conf;" in home
    rules = items[key]["data"].get("page-settings.conf", "")
    for old, new in re.findall(r"sub_filter '([^']+)' '([^']*)';", rules):
        html = html.replace(old, new)
    link = html.split('rel="search"')[1].split("/>")[0]
    assert unescape(link.split('title="')[1].split('"')[0]) == title
    assert 'rel="search"' in html
    assert 'href="/opensearch.xml"' in html
    xml = items[key]["data"]["opensearch.xml"]
    location = location.replace("$scheme", "https")
    for old, new in re.findall(r"sub_filter '([^']+)' '([^']*)';", location):
        xml = xml.replace(
            old, new.replace("$website_authority", "example.test")
        )
    root = ElementTree.fromstring(xml)
    assert root.findtext("{*}ShortName") == title[:16].rstrip()
    assert root.findtext("{*}LongName") == title
    assert root.findtext("{*}Language") == language
    [url] = root.findall("{*}Url")
    assert url.attrib["type"] == "text/html"
    question = "「河川」 + # %"
    target = urlsplit(
        url.attrib["template"].replace("{searchTerms}", quote(question))
    )
    assert (target.scheme, target.netloc, target.path, target.query) == (
        "https",
        "example.test",
        "/",
        "",
    )
    assert parse_qs(target.fragment) == {"q": [question]}


def test_local_settings_reach_the_first_html_and_security_file(site, capsys):
    page = {
        "language": "en",
        "description": {"zh": "館藏", "en": "Collections"},
        "examples": ["Books"],
        "map": [2.2, 48.8, 2.5, 48.9],
        "help_lines": [{"number": "112", "name": "Emergency"}],
    }
    for operator, contact in (
        (
            {"security": "https://example.org/report"},
            "https://example.org/report",
        ),
        ({"email": "help@example.org"}, "mailto:help@example.org"),
    ):
        items, values, _ = site[0](capsys, page=page, operator=operator)
        key = values["inputs"]["gatewaySettings"]
        data = items[key]["data"]
        assert (
            data["active.conf"].count("include /etc/nginx/k3s/page-*.conf;")
            == 2
        )
        text = data["page-settings.conf"]
        for word in (
            "Collections",
            "Books",
            "Emergency",
            "112",
            "48.9",
            contact,
        ):
            assert word in text
        assert 'lang="en"' in text and "en_US" in text


@pytest.mark.parametrize(
    "page",
    [
        {"language": "fr"},
        {"map": [2, 1, 0, 4]},
        {"map": [0, 1, 3, 92]},
        {"examples": ["x"] * 4},
        {"examples": ['"' * 512]},
        {"examples": [{"en": "Book"}]},
        {"help_lines": [{"number": 112, "name": "Emergency"}]},
        {"help_lines": [{"number": "1;2", "name": "Emergency"}]},
        {"source_code": "https://example.org/code?name=a b"},
    ],
)
def test_bad_local_settings_stop_the_release(site, capsys, page):
    with pytest.raises(ValueError, match="page." + next(iter(page))):
        site[0](capsys, page=page)


def test_broken_logo(folder):
    file = folder / "site.yaml"
    file.write_text("page: {logo: mark.png}")
    logo = folder / "mark.png"
    png = make_png(192, bytes(193 * 192))
    for broken in (
        png[:16] + png[16:24] + png[-12:],
        png[:29] + bytes(4) + png[33:],
        make_png(192, b""),
        make_png(192, b"\x05" + bytes(193 * 192 - 1)),
        make_png(192, bytes(193 * 192 + 1)),
    ):
        logo.write_bytes(broken)
        with pytest.raises(ValueError, match="PNG"):
            settings.site_overrides("site", ["-f", file], install=False)


def test_repeat_logo(folder):
    file = folder / "site.yaml"
    file.write_text("page: {logo: mark.png}")
    picture = make_png(192, bytes(193 * 192))
    (folder / "mark.png").write_bytes(picture)
    work = folder / "work"
    work.mkdir()
    stored = work / "values.json"
    settings._release_values("site", work, ["-f", file])
    shutil.copyfile(work / "normalized.json", stored)
    again = settings._release_values("site", work, ["-f", stored])
    assert settings._page(again)[1] == picture


def test_a_logo_is_bound_to_its_bytes_and_the_gateway(site, capsys, folder):
    file = folder / "site.yaml"
    file.write_text("page: {logo: mark.png}")
    logo = folder / "mark.png"
    names = []
    for size in (256, 512, 256):
        page = {"logo": logo.name}
        picture = make_png(size, bytes((size + 1) * size))
        logo.write_bytes(picture)
        items, values, _ = site[0](capsys, files=("-f", str(file)), page=page)
        key = values["inputs"]["gatewaySettings"]
        names.append(key)
        gateway = items[key]
        assert gateway["binaryData"] == {
            "logo.png": b64encode(picture).decode()
        }
        text = "".join(gateway["data"].values())
        assert "/favicon.ico" in text and "apple-touch-icon" in text
        assert text.count("disable_symlinks off;") == 4
        assert f"/assets/site-{sha256(picture).hexdigest()[:8]}.png" in text
        assert f'content="{size}"' in text
    assert names[0] == names[2] != names[1]
    logo.write_bytes(b"<svg/>")
    with pytest.raises(ValueError, match=r"page.logo .*PNG"):
        site[0](capsys, files=("-f", str(file)), page={"logo": logo.name})


def test_the_first_html_and_outages_name_the_same_search(site, capsys):
    title = """圖書館 & "' <b> $host \\ @@HOST@@"""
    description = {"zh": "找 <資料>", "en": "Find & read"}
    page = {"title": title, "description": description}
    items, names, _ = site[0](capsys, page=page)
    proxy_config = front_proxy_config.render_front_proxy(
        "https://search.example.org",
        "origin.example.org",
        "192.0.2.1",
        443,
        client_cidrs=["192.0.2.1/32"],
        title=title,
    )
    items["vm"] = {"data": {"nginx": proxy_config.decode()}}
    for name in items:
        if name.startswith(("sessions-", "office-")):
            continue
        text = "".join(items[name]["data"].values())
        assert "depositar AI" not in text or name.startswith("gateway-")
        assert "圖書館 &amp;" in text
        assert "&#36;host" in text and "&#92;" in text
        assert "&lt;b&gt;" in text
        if name.startswith("gateway-"):
            assert "找 &lt;資料&gt;" in text
            assert "Find &amp; read" in text
        else:
            count = 8 if name.startswith("entry-") else 4
            assert text.count("圖書館 &amp;") == count
    assert site[0](capsys, page=page)[1] == names


def test_the_old_title_moves_to_page(tmp_path, capsys):
    given = tmp_path / "site.yaml"
    given.write_text("site: {title: Library}\n")
    normalized = settings._release_values("site", tmp_path, ["-f", given])
    assert normalized["page"] == {"title": "Library"}
    assert "title" not in normalized["site"]
    given.write_text("site: {title: Library}\npage: {title: Other}\n")
    with pytest.raises(ValueError, match="site.title and page.title disagree"):
        settings.site_overrides("site", ["-f", given], install=True)

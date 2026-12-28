"""Render the settings of the site's entry for a release."""

import json
import re
import runpy
import shutil
import struct
import subprocess
import zlib
from base64 import b64encode
from hashlib import sha256
from html import unescape
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, quote, urlsplit
from xml.etree import ElementTree

import pytest

from depositarai import private_io
from depositarai.catalog import embedding
from depositarai.operations import cli
from depositarai.operations.deployment import front_proxy_config
from depositarai.operations.deployment.public_entry import mode
from depositarai.operations.deployment.release import (
    commands as release_commands,
)
from depositarai.operations.deployment.release import helm_errors, settings
from depositarai.operations.deployment.release.slot import stored_slot
from depositarai.operations.shared import openssl
from scripts.ci.source.catalog_recipe_output import build_sample

from .chart import helm
from .test_my_site import render

VALUES = {
    "inputs": {
        "entryTLS": "entry-tls",
        "entrySettings": "entry-old",
        "entryMode": "mode",
    },
    "entryPolicy": {"quota_per_guest": 30, "quota_per_network": 60},
    "countryCollector": {"namespace": "monitoring", "release": "metrics"},
    "entry": {
        "origin": "https://office.example.test",
        "proxy": {
            "frontMachineCIDR": "192.0.2.7/32",
            "enabled": True,
            "clientFingerprints": ["a" * 64],
        },
    },
}


@pytest.fixture
def folder(tmp_path):
    """Make the certificates, and the files of the release script."""
    for name in ("public-edge", "public-entry"):
        subject = ("-subj", f"/CN={name}", "-keyout", tmp_path / "key")
        curve = ("-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1")
        openssl.run(
            "req",
            "-x509",
            "-nodes",
            *curve,
            *subject,
            "-out",
            tmp_path / f"{name}.pem",
        )
    images = {
        "installed": {
            "web": "web:old",
            "frontMachineListener": "own",
            "api": "a@1",
            "retired": "old",
        },
        "images": {"web": "web:new", "api": "a@1"},
    }
    for name, rows in images.items():
        file = tmp_path / f"{name}.json"
        file.write_text(json.dumps({"images": rows}))
    return tmp_path


@pytest.fixture
def site(monkeypatch, folder):
    """Return a function that renders, and a log of what it reads."""
    texts = {
        r"jsonpath={.data.public-edge\.pem}": "public-edge.pem",
        r"jsonpath={.data.public-entry\.pem}": "public-entry.pem",
    }
    objects = {
        "entry-old": {"abuse.js": "old line\n"},
        "mode": {"open": "normal"},
    }
    reads, stored, empty = [], [], {}

    def kubectl(tool, scope, action, arguments, *, timeout, log_stderr=True):
        if action == "apply":
            assert (tool, arguments[0]) == ("kubectl", "--server-side")
            stored.append(json.loads(arguments[-1].read_text()))
            return b"applied\n"
        assert (tool, action) == ("kubectl", "get")
        kind, *name, _, _, output = arguments
        if kind == "secret":
            assert not log_stderr
        reads.append((kind, *name, output))
        if output == empty.get("output"):
            return b""
        if output in texts:
            return b64encode((folder / texts[output]).read_bytes())
        if kind == "service":
            return b"192.0.2.10"
        if kind == "nodes":
            return b"198.51.100.0/24"
        data = objects.get(name[0])
        return json.dumps({"data": data}).encode() if data else b""

    monkeypatch.setattr(release_commands, "_run", kubectl)

    def render(capsys, *options, missing=None, files=(), **changes):
        empty["output"] = missing
        stored.clear()
        values = VALUES | changes
        monkeypatch.setattr(settings, "merged_values", lambda *_: values)
        settings.main(*options, "site", folder, *files)
        values = json.loads((folder / "settings.json").read_text())
        rows = [row for objects in stored for row in objects["items"]]
        items = {row["metadata"]["name"]: row for row in rows}
        return items, values, capsys.readouterr().out

    return render, reads


def mount_switch(folder, data):
    for name in ("open", "previous", "summary"):
        path = folder / name
        if name in data:
            path.write_text(data[name])
        else:
            path.unlink(missing_ok=True)


def _move_switch(args, data, config, synced):
    test, move = json.loads(args[-1])
    assert test["value"] == config["metadata"]["resourceVersion"]
    if move["op"] == "add":
        if move["path"] == "/data/summary":
            data["summary"] = move["value"]
            synced.clear()
            return
        assert move["path"] == "/data"
        data.update(move["value"])
        return
    if move["op"] == "replace":
        data["open"] = move["value"]
        return
    assert move["op"] == "move"
    data[move["path"].split("/")[-1]] = data.pop(move["from"].split("/")[-1])
    synced.clear()


@pytest.fixture
def entry_switch(monkeypatch, tmp_path, start):
    data = {"open": start, "other": "keep"}
    config = {"metadata": {"resourceVersion": "1"}, "data": data}
    values = VALUES | {
        "entryPolicy": {"tightened_quotas": {"quota_global": 1}}
    }
    if start == "normal":
        values = VALUES
    values = values | {"storage": {"folder": str(tmp_path)}}
    pods = [
        {"metadata": {"name": a}, "status": {"phase": "Running"}}
        for a in ("old", "new")
    ]
    synced = set()
    mounted = tmp_path / "open"
    nginx = tmp_path / "nginx.conf"
    nginx.write_text(f"set $entry_open '{mounted}';\n")

    def run(tool, scope, action, args, **options):
        assert scope == ("--namespace", "site")
        if tool == "helm":
            return json.dumps(values).encode()
        if action == "get":
            row = config if args[0] == "configmap" else {"items": pods}
            return json.dumps(row).encode()
        if action == "patch":
            _move_switch(args, data, config, synced)
        if action == "annotate":
            synced.add(args[1])
            mount_switch(tmp_path, data)
        if action == "exec":
            assert args[0] in synced
            shell = list(args[4:])
            shell[2] = shell[2].replace("/etc/nginx/nginx.conf", str(nginx))
            subprocess.run(shell, check=True, timeout=5)
        return b""

    monkeypatch.setattr(release_commands, "_run", run)
    monkeypatch.setattr(mode, "MODE_OPEN_FILE", str(mounted))
    monkeypatch.setattr(mode, "SUMMARY_MODE_FILE", str(tmp_path / "summary"))
    monkeypatch.setenv("WEB_SUMMARY_MODE_FILE", str(tmp_path / "summary"))
    monkeypatch.setenv("SITE_NAMESPACE", "site")
    monkeypatch.setenv("HELM_RELEASE", "library")
    return data, synced


@pytest.mark.parametrize("start", ["normal", "tightened"])
def test_close_and_open_restore_the_selected_quotas(entry_switch, start):
    data, synced = entry_switch
    with patch("sys.argv", ["depositarai.py"]):
        for _ in range(2):
            assert cli.main(["entry", "close"]) == 0
            assert data == {"previous": start, "other": "keep"}
            assert synced == {"old", "new"}
        assert cli.main(["entry", "open"]) == 0
        assert data == {"open": start, "other": "keep"}
        assert synced == {"old", "new"}
        if start == "normal":
            with pytest.raises(SystemExit, match="1"):
                cli.main(["entry", "limit"])
            assert data["open"] == "normal"


@pytest.mark.parametrize("start", ["normal", "tightened"])
def test_summary_switch_keeps_quotas_and_syncs_the_website(
    entry_switch, start
):
    data, synced = entry_switch
    with patch("sys.argv", ["depositarai.py"]):
        for action, stored in (
            ("summaries-on-request", "manual"),
            ("summaries-automatic", "automatic"),
            ("manual", "manual"),
            ("automatic", "automatic"),
        ):
            assert cli.main(["entry", action]) == 0
            assert data == {"open": start, "other": "keep", "summary": stored}
            assert synced == {"old", "new"}


@pytest.mark.parametrize(
    ("models", "state"),
    [
        ({"answer": {"api": "ollama"}, "reranker": {"enabled": True}}, "on"),
        ({"answer": {"api": "ollama"}, "reranker": {"enabled": False}}, "off"),
        ({"reranker": {"enabled": True}}, "off"),
    ],
)
@pytest.mark.parametrize(
    ("action", "text"),
    [
        ("summaries-on-request", "Summaries only when a visitor asks"),
        ("summaries-automatic", "Summaries for each search"),
    ],
)
def test_entry_reports_summary_mode_and_availability(
    models, state, action, text, capsys
):
    with (
        patch.object(settings, "entry_mode", return_value={"data": {}}),
        patch.object(mode, "_write"),
        patch.object(mode, "_sync"),
    ):
        mode._apply(
            ("--namespace", "site"), VALUES | {"models": models}, action
        )
    out = capsys.readouterr().out
    assert out.startswith(text)
    assert ("writes no summaries" in out) == (state == "off")


def test_a_release_checks_the_switch_before_visitors_arrive(site, capsys):
    render, _ = site
    with pytest.raises(ValueError, match="inputs.entryMode"):
        render(capsys, inputs=VALUES["inputs"] | {"entryMode": "missing"})
    _, _, output = render(capsys)
    assert "entryPolicy.tightened_quotas" in output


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
    ],
)
def test_bad_local_settings_stop_the_release(site, capsys, page):
    with pytest.raises(ValueError, match="page." + next(iter(page))):
        site[0](capsys, page=page)


def _png(size, pixels):
    def chunk(kind, body):
        crc = zlib.crc32(kind + body)
        return (
            struct.pack(">I", len(body)) + kind + body + struct.pack(">I", crc)
        )

    header = struct.pack(">IIBBBBB", size, size, 8, 0, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(pixels))
        + chunk(b"IEND", b"")
    )


def test_catalog_normalization_preserves_path_case_and_rejects_bad_paths(
    tmp_path,
):
    given = tmp_path / "site.yaml"
    given.write_text(
        'site: {address: "https://CKAN.Example.ORG/Data/", '
        "name: {zh: 館藏, en: Library}}\n"
        "storage: {folder: /site/}\n"
        "sharedSearches: {hostPath: /shared/, directory: /records/}\n"
    )
    values = settings.site_overrides("site", ["-f", given], install=True)
    assert values["site"]["address"] == "https://ckan.example.org/Data"
    assert values["storage"]["folder"] == "/site"
    assert values["sharedSearches"]["hostPath"] == "/shared"
    assert values["sharedSearches"]["directory"] == "/records"
    original = given.read_text()
    for path in ("//", "/../", "/./", "?query", "/%2f/"):
        given.write_text(original.replace("Data/", "Data" + path))
        with pytest.raises(ValueError, match="address"):
            settings.site_overrides("site", ["-f", given], install=True)


def test_empty_policy_renders_the_same_limits_as_defaults(site, capsys):
    from depositarai.operations.deployment.public_entry.policy import (
        QUOTA_DEFAULTS,
    )

    render_settings = site[0]
    empty = render_settings(capsys, entryPolicy={})[1]
    explicit = render_settings(capsys, entryPolicy=QUOTA_DEFAULTS)[1]
    assert empty == explicit


def test_release_cannot_change_the_catalog_source(folder):
    installed = folder / "values.json"
    installed.write_text('{"sourceRevision":"a","site":null}')
    values = folder / "site.yaml"
    values.write_text(
        "site: {address: https://example.org, name: {zh: 館藏, en: Library}, "
        "filter: '', fields: {}, types: []}"
    )
    with pytest.raises(ValueError, match="make-the-catalog-anew"):
        settings.main("site", folder, "-f", installed, "-f", values)
    assert not (folder / "settings.json").exists()


@pytest.mark.parametrize("slot", [None, "first", "a" * 16])
def test_embedding_change_stops_before_settings_are_stored(
    site, folder, capsys, slot
):
    (folder / "catalog").mkdir()
    built = build_sample(folder / "catalog")
    identity = {
        "bundle": built["bundle_id"],
        "manifest": built["manifest_sha256"],
        "embeddingManifest": embedding.C1_MODEL_DIGEST,
    }
    storage = {
        "folder": str(folder),
        "bundle": str(
            Path(built["bundle_path"]).relative_to(folder / "catalog")
        ),
    }
    files = ()
    if slot:
        active = {
            "slot": slot,
            "bundle_id": built["bundle_id"],
            "manifest": built["manifest_sha256"],
            "bundle_path": built["bundle_path"],
        }
        journal = folder / "refresh.json"
        journal.write_text(json.dumps({"active": active}))
        journal.chmod(0o600)
        files = ("--refresh-root", str(folder))
    if slot and slot != "first":
        # The chart still names the seed. Only the promoted catalog is mounted.
        identity.update(bundle="b" * 64, manifest="c" * 64)
        storage = {}
    with pytest.raises(
        ValueError, match="catalog_embedding_mismatch.*make-the-catalog-anew"
    ):
        site[0](
            capsys,
            files=files,
            identity=identity,
            storage=storage,
            refresh={"slot": slot},
        )
    assert site[1] == []
    assert not (folder / "objects.json").exists()


def test_dictionary_mismatch(folder):
    data = folder / "dictionary"
    shutil.copytree(
        settings.CHART.parents[1] / "config/opensearch/dictionary", data
    )
    (data / "en/stopwords.txt").write_text("old")
    with pytest.raises(ValueError, match="dictionary"):
        settings.main(
            "--pull-only", "site", folder, "--set", f"storage.folder={folder}"
        )


def test_dictionary_on_a_separate_volume(folder, monkeypatch):
    words = folder / "words"
    shutil.copytree(
        settings.CHART.parents[1] / "config/opensearch/dictionary", words
    )
    objects = {
        "pvc": {"spec": {"volumeName": "words"}},
        "pv": {
            "spec": {
                "local": {"path": str(words)},
                "claimRef": {"name": "terms", "namespace": "site"},
            }
        },
    }
    monkeypatch.setattr(
        settings,
        "get",
        lambda ns, kind, *args, **kw: json.dumps(objects[kind]).encode(),
    )
    options = [
        "--pull-only",
        "site",
        folder,
        "--set",
        "inputs.catalogDictionary=terms",
    ]
    settings.main(*options)
    (words / "en/stopwords.txt").write_text("old")
    with pytest.raises(ValueError, match="dictionary"):
        settings.main(*options)


def test_broken_logo(folder):
    file = folder / "site.yaml"
    file.write_text("page: {logo: mark.png}")
    logo = folder / "mark.png"
    png = _png(192, bytes(193 * 192))
    for broken in (
        png[:16] + png[16:24] + png[-12:],
        png[:29] + bytes(4) + png[33:],
        _png(192, b""),
        _png(192, b"\x05" + bytes(193 * 192 - 1)),
        _png(192, bytes(193 * 192 + 1)),
    ):
        logo.write_bytes(broken)
        with pytest.raises(ValueError, match="PNG"):
            settings.site_overrides("site", ["-f", file], install=False)


def test_repeat_logo(folder):
    file = folder / "site.yaml"
    file.write_text("page: {logo: mark.png}")
    picture = _png(192, bytes(193 * 192))
    (folder / "mark.png").write_bytes(picture)
    work = folder / "work"
    work.mkdir()
    stored = work / "values.json"
    settings._release_values("site", work, ["-f", file])
    shutil.copyfile(work / "normalized.json", stored)
    again = settings._release_values("site", work, ["-f", stored])
    assert settings._page(again)[1] == picture


@pytest.mark.parametrize("start", ["normal"])
def test_entry_lock(entry_switch, tmp_path, capsys):
    guide = Path("docs/guide/operations/open-to-visitors.md").read_text()
    at_once = 'echo unknown > "${EDGE_TLS_VM_DIR:?}/maintenance"'
    assert at_once in guide
    # Without the name, the shell would write below / and the site stay open.
    pages = [page.read_text() for page in Path("docs").rglob("*.md")]
    folders = re.findall(
        r'^ *(?:echo|date) .*> ?"(.+)/maintenance"$', "\n".join(pages), re.M
    )
    assert len(folders) == 5
    assert all(re.fullmatch(r"\$\{\w+:\?\}", name) for name in folders)
    for action in ("close", "open"):
        with (
            private_io.locked_directory(tmp_path),
            patch("sys.argv", ["entry", action]),
            pytest.raises(SystemExit, match="1"),
        ):
            mode.main()
        shown = capsys.readouterr().err
        assert "The site folder is locked" in shown
        # The way that needs no lock closes the site. It can't open it.
        assert (at_once in shown) == (action == "close")
    assert "open" in entry_switch[0]


@pytest.mark.parametrize("start", ["normal"])
def test_older_entry(entry_switch, capsys):
    data, _ = entry_switch
    data.clear()
    with patch("sys.argv", ["entry", "close"]):
        assert mode.main() == 0
    assert "closed" in capsys.readouterr().out
    with patch("sys.argv", ["entry", "open"]):
        assert mode.main() == 0
    assert data["open"] == "normal"
    data["previous"] = "tightened"
    with patch("sys.argv", ["entry", "open"]):
        assert mode.main() == 0
    assert "open" in capsys.readouterr().out


@pytest.mark.parametrize("start", ["normal"])
def test_gone_pod(entry_switch, monkeypatch):
    run = release_commands._run

    def gone(*args, **options):
        if args[2] == "annotate" and args[3][1] == "old":
            raise release_commands.ReleaseError("kubectl annotate failed")
        if args[2] == "get" and args[3][0] == "pod":
            return b""
        return run(*args, **options)

    monkeypatch.setattr(release_commands, "_run", gone)
    with patch("sys.argv", ["entry", "close"]):
        assert mode.main() == 0


@pytest.mark.parametrize("start", ["normal"])
def test_entry_lost_reply(entry_switch, monkeypatch, capsys):
    run = release_commands._run

    def lost(*args, **options):
        if args[2] == "annotate":
            raise release_commands.ReleaseError("kubectl annotate failed")
        return run(*args, **options)

    monkeypatch.setattr(release_commands, "_run", lost)
    with (
        patch("sys.argv", ["entry", "close"]),
        pytest.raises(SystemExit) as error,
    ):
        mode.main()
    assert error.value.code == 1
    assert mode.UNCONFIRMED in capsys.readouterr().err
    assert "open" not in entry_switch[0]


def test_entry_missing_names(monkeypatch, capsys):
    for key in ("SITE_NAMESPACE", "HELM_RELEASE"):
        monkeypatch.setenv("SITE_NAMESPACE", "site")
        monkeypatch.setenv("HELM_RELEASE", "library")
        monkeypatch.delenv(key)
        with patch("sys.argv", ["entry", "close"]), pytest.raises(SystemExit):
            mode.main()
        assert key in capsys.readouterr().err


def test_entry_names_a_missing_helm(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("SITE_NAMESPACE", "site")
    monkeypatch.setenv("HELM_RELEASE", "library")
    monkeypatch.setenv("PATH", str(tmp_path))
    with patch("sys.argv", ["entry", "close"]), pytest.raises(SystemExit):
        mode.main()
    error = capsys.readouterr().err
    assert error.startswith("helm isn't on your PATH")
    assert "settings" not in error


@pytest.mark.parametrize("start", ["tightened"])
def test_entry_retries_and_mistakes(entry_switch, capsys):
    data, _ = entry_switch
    with patch("sys.argv", ["entry", "limt"]), pytest.raises(SystemExit):
        mode.main()
    for action in ("normal", "limit"):
        with patch("sys.argv", ["entry", action]):
            assert mode.main() == 0
            assert mode.main() == 0
        assert data["open"] in capsys.readouterr().out.lower()


@pytest.mark.parametrize("start", ["tightened"])
def test_entry_interrupt_and_retry(entry_switch, monkeypatch, capsys):
    run = release_commands._run

    def interrupt(*args, **options):
        result = run(*args, **options)
        if args[2] == "patch":
            raise KeyboardInterrupt
        return result

    for action in ("close", "open", "normal", "limit"):
        with patch("sys.argv", ["entry", action]):
            monkeypatch.setattr(release_commands, "_run", interrupt)
            with pytest.raises(KeyboardInterrupt):
                mode.main()
            monkeypatch.setattr(release_commands, "_run", run)
            assert mode.main() == 0
            assert mode.main() == 0
            assert capsys.readouterr().out


def test_a_logo_is_bound_to_its_bytes_and_the_gateway(site, capsys, folder):
    file = folder / "site.yaml"
    file.write_text("page: {logo: mark.png}")
    logo = folder / "mark.png"
    names = []
    for size in (256, 512, 256):
        page = {"logo": logo.name}
        picture = _png(size, bytes((size + 1) * size))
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


def test_a_release_names_the_settings_after_their_content(site, capsys):
    render, reads = site
    items, values, _ = render(capsys)
    entry = values["inputs"]["entrySettings"]
    listener_settings = values["entry"]["proxy"]["settings"]
    assert values["countryCollector"] == {"entrySettings": entry}
    assert {*values["inputs"].values(), listener_settings} == set(items)
    assert all(item["immutable"] for item in items.values())
    nginx = items[entry]["data"]["antibot-nginx.conf"]
    assert "metrics-obs-country.monitoring.svc" in nginx
    assert "set_real_ip_from 198.51.100.0/24;" in nginx
    assert "192.0.2.7/32" in items[listener_settings]["data"]["nginx.conf"]
    assert render(capsys)[1] == values
    # A new quota changes only the settings of the public entry.
    changed = render(capsys, entryPolicy={"quota_per_guest": 40})[1]
    assert changed["inputs"].pop("entrySettings") != entry
    values["inputs"].pop("entrySettings")
    del changed["countryCollector"], values["countryCollector"]
    assert changed == values
    # No private key leaves the cluster.
    assert not any(".key" in read[-1] for read in reads)
    assert ("secret", "entry-tls", "json") not in reads


@pytest.mark.parametrize("name", ["a" * 44, "a" * 42 + "-b"])
def test_country_collector_uses_the_chart_service_name(site, capsys, name):
    country = {"release": name, "namespace": "monitoring"}
    items, values, _ = site[0](capsys, countryCollector=country)
    entry = values["inputs"]["entrySettings"]
    nginx = items[entry]["data"]["antibot-nginx.conf"]
    service = name[:43].removesuffix("-") + "-obs-country"
    assert f"{service}.monitoring.svc" in nginx
    assert f"{name}-obs-country.monitoring.svc" not in nginx


def test_the_changes_are_shown_before_a_release(site, capsys):
    items, values, shown = site[0](capsys)
    assert "\n-old line\n" in shown
    assert "- web: web:old\n+ web: web:new\n" in shown
    assert "Settings that" in shown
    assert "- retired: old\n+ retired: none" in shown
    assert "frontMachineListener:" not in shown
    assert {item["kind"] for item in items.values()} == {"ConfigMap"}
    # Before a release, the same list appears, and the cluster stays as it is.
    assert site[0](capsys, "--pull-only") == (
        {},
        values,
        shown.removesuffix("applied\n"),
    )


def test_a_site_without_visitors_gets_the_inner_settings(site, capsys):
    render, _ = site
    named = render(capsys)[1]["inputs"]
    inputs = {"entryTLS": "entry-tls"}
    items, values, shown = render(capsys, inputs=inputs, entry={})
    # They are the same as those of a site with a machine in front.
    del named["entrySettings"]
    assert values == {"inputs": named}
    assert set(named.values()) == set(items)
    assert "+ gateway-settings, which is new\n" in shown


def test_the_check_without_visitors_needs_the_whole_entry(site, capsys):
    open_to_all = site[0](capsys)
    proxy = VALUES["entry"]["proxy"] | {"enabled": False, "precheck": True}
    entry = VALUES["entry"] | {"proxy": proxy}
    assert site[0](capsys, entry=entry)[:2] == open_to_all[:2]


def test_a_private_release_replaces_its_own_old_gateway(site, capsys):
    inputs = {"entryTLS": "entry-tls"}
    old = site[0](capsys, inputs=inputs, entry={})[1]["inputs"]
    items, values, _ = site[0](
        capsys, inputs=inputs | old, entry={}, page={"title": "Library"}
    )
    changed = old | values["inputs"]
    assert changed["gatewaySettings"] != old["gatewaySettings"]
    assert changed["sessionsSettings"] == old["sessionsSettings"]
    gateway = items[changed["gatewaySettings"]]["data"]
    assert "Library" in gateway["page-settings.conf"]


def test_private_upgrade_refreshes_the_session_store_with_the_logo(
    site, folder, capsys
):
    render, _ = site
    inputs = {"entryTLS": "entry-tls"}
    items, values, _ = render(capsys, inputs=inputs, entry={})
    installed = values["inputs"]
    sessions = items[installed["sessionsSettings"]]["data"]
    assert " +zcount +zscore" in sessions["start.sh"]
    old = {
        **sessions,
        "start.sh": sessions["start.sh"].replace(" +zcount +zscore", ""),
    }
    previous = settings.stored("sessions-settings", old)
    installed["sessionsSettings"] = previous["metadata"]["name"]
    logo = folder / "mark.png"
    logo.write_bytes(_png(192, bytes(193 * 192)))
    items, values, _ = render(
        capsys,
        inputs=inputs | installed,
        entry={},
        page={"logo": str(logo)},
    )
    names = values["inputs"]
    assert items[names["sessionsSettings"]]["data"] == sessions
    assert "logo.png" in items[names["gatewaySettings"]]["binaryData"]


@pytest.mark.parametrize("name", ["own", "sessions-settings-custom"])
def test_private_release_keeps_an_operator_session_store(site, capsys, name):
    inputs = {"entryTLS": "entry-tls", "sessionsSettings": name}
    items, values, _ = site[0](capsys, inputs=inputs, entry={})
    assert set(values["inputs"]) == {"gatewaySettings"}
    assert set(items) == {values["inputs"]["gatewaySettings"]}


def test_an_own_gateway_does_not_keep_our_old_session_store(site, capsys):
    inputs = {
        "entryTLS": "entry-tls",
        "gatewaySettings": "gateway-settings-custom",
        "sessionsSettings": f"sessions-settings-{'0' * 16}",
    }
    items, values, _ = site[0](capsys, inputs=inputs, entry={})
    assert set(values["inputs"]) == {"sessionsSettings"}
    sessions = items[values["inputs"]["sessionsSettings"]]["data"]
    assert " +zcount +zscore" in sessions["start.sh"]


def test_named_settings_of_a_site_without_visitors_stay(site, capsys):
    inputs = {"entryTLS": "entry-tls", "gatewaySettings": "own"}
    items, values, _ = site[0](capsys, inputs=inputs, entry={})
    assert (items, values) == ({}, {})


@pytest.mark.parametrize(
    ("policy", "message"),
    [
        (
            {"quota_window_seconds": "7" * 8},
            "limits_invalid: quota_window_seconds: expected a whole number "
            "from 60 to 604800, found text",
        ),
        (
            {"quota_global": 0},
            "limits_invalid: quota_global: expected a whole number from 1 to "
            "100000, found 0",
        ),
        (
            {"quota_per_guest": 500},
            "network_limits_invalid: quota_per_guest: 500 in 3600 s doesn't "
            "fit into quota_per_network, 60 in 3600 s",
        ),
        (
            {"quota_global": 5},
            "network_limits_invalid: quota_per_network: 60 in 3600 s doesn't "
            "fit into a quarter of quota_global, 5 in 3600 s",
        ),
        (
            {"session_per_network": 9},
            "session_limits_invalid: session_per_guest: 10 in 3600 s doesn't "
            "fit into session_per_network, 9 in 3600 s",
        ),
        (
            {"abuse_allowlist": ["192.0.2.0/24", "198.51.100.7/24"]},
            "abuse_allowlist: abuse_allowlist, entry 2: expected the first "
            "address and the prefix of a new network, at least /24 (IPv6 /64)",
        ),
    ],
)
def test_the_program_prints_which_value_is_wrong(
    site, folder, monkeypatch, policy, message
):
    printed = failure(folder, monkeypatch, VALUES | {"entryPolicy": policy})
    assert printed == f"k3s_settings_failed (public_entry_{message})"


def failure(folder, monkeypatch, values):
    """Run the program with these values, and return its last line."""
    fake = release_commands._run

    def run(tool, *arguments, **options):
        if tool == "helm":
            return json.dumps(values).encode()
        return fake(tool, *arguments, **options)

    monkeypatch.setattr(release_commands, "_run", run)
    monkeypatch.setattr("sys.argv", ["k3s-settings", "site", str(folder)])
    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(settings.__file__, run_name="__main__")
    return str(stopped.value)


ORIGIN = "entry.origin: expected https:// and the name of the site"
SOURCE_CIDR = (
    "entry.proxy.frontMachineCIDR: expected one IPv4 address with /32"
)
FINGERPRINTS = "entry.proxy.clientFingerprints: expected a list of one or"


@pytest.mark.parametrize(
    ("origin", "proxy", "message"),
    [
        ("https://office.example.test/", {}, ORIGIN),
        ("https://Office.example.test", {}, ORIGIN),
        ("http://office.example.test", {}, ORIGIN),
        (
            "https://office.example.test",
            {"frontMachineCIDR": "192.0.2.0/24"},
            SOURCE_CIDR,
        ),
        (
            "https://office.example.test",
            {"frontMachineCIDR": "192.0.2.7"},
            SOURCE_CIDR,
        ),
        (
            "https://office.example.test",
            {"frontMachineCIDR": "vm.example.test/32"},
            SOURCE_CIDR,
        ),
        *(
            (
                "https://office.example.test",
                {"clientFingerprints": value},
                FINGERPRINTS,
            )
            # openssl -fingerprint prints the first form.
            for value in ([":".join(["AB"] * 32)], "a" * 64, ["a" * 64] * 2)
        ),
        (
            "",
            {"frontMachineCIDR": ""},
            "set entry.origin, entry.proxy.frontMachineCIDR",
        ),
    ],
)
def test_a_typing_error_in_the_listener_is_named(
    site, folder, monkeypatch, origin, proxy, message
):
    proxy = VALUES["entry"]["proxy"] | proxy
    entry = {"origin": origin, "proxy": proxy}
    printed = failure(folder, monkeypatch, VALUES | {"entry": entry})
    assert printed.startswith(f"k3s_settings_failed ({message}")


@pytest.mark.parametrize(
    ("policy", "message"),
    [
        ({"quota_per_visitor": 1}, "public_entry_fields"),
        ({"quota_per_guest": 500}, "public_entry_network_limits_invalid"),
        ({"abuse_allowlist": ["0.0.0.0/0"]}, "public_entry_abuse_allowlist"),
    ],
)
def test_a_wrong_policy_stops_the_release(site, capsys, policy, message):
    with pytest.raises(ValueError, match=message):
        site[0](capsys, entryPolicy=policy)


def test_listener_reports_all_bad_fields_before_reading_secrets(
    site, folder, monkeypatch
):
    proxy = VALUES["entry"]["proxy"] | {
        "frontMachineCIDR": "private",
        "clientFingerprints": ["private"],
    }
    values = VALUES | {"entry": {"origin": "private", "proxy": proxy}}
    message = failure(folder, monkeypatch, values)
    assert all(
        field in message for field in (ORIGIN, SOURCE_CIDR, FINGERPRINTS)
    )
    assert "private" not in message
    assert not site[1]


def test_a_missing_value_stops_the_release_and_is_named(site, capsys):
    proxy = VALUES["entry"]["proxy"] | {"clientFingerprints": []}
    with pytest.raises(ValueError, match="clientFingerprints"):
        site[0](capsys, entry=VALUES["entry"] | {"proxy": proxy})
    for output, message in (
        (r"jsonpath={.data.public-edge\.pem}", "entry-tls has no public-edge"),
        ("jsonpath={.spec.clusterIP}", "kube-dns has no IPv4 address"),
    ):
        with pytest.raises(ValueError, match=message):
            site[0](capsys, missing=output)


@pytest.mark.parametrize(
    "name", ["refresh.capacityReader", "eligibility.writer", "notice.writer"]
)
def test_an_old_name_of_the_refresh_user_stops_the_release(
    site, folder, capsys, name
):
    part, field = name.split(".")
    installed = {"images": {}, part: {field: "fixture"}}
    (folder / "installed.json").write_text(json.dumps(installed))
    with pytest.raises(ValueError, match=f"^refresh.user must .* {name}$"):
        site[0](capsys)
    assert not (folder / "settings.json").exists()
    assert site[0](capsys, refresh={"user": "fixture"})[1]


@pytest.mark.skipif(not shutil.which("helm"), reason="needs Helm")
def test_the_values_of_a_chart_can_come_first(tmp_path):
    chart, given = tmp_path / "chart", tmp_path / "given.yaml"
    chart.mkdir()
    (chart / "values.yaml").write_text("size: 1\ncolour: red\n")
    schema = '{"properties": {"size": {"type": "integer"}}}'
    (chart / "values.schema.json").write_text(schema)
    files = sorted(chart.iterdir())
    given.write_text("size: 2\n")
    merged = settings.merged_values("site", ("-f", given), *files)
    assert merged == {"size": 2, "colour": "red"}
    given.write_text("size: large\n")
    with pytest.raises(ValueError, match="helm template failed"):
        settings.merged_values("site", ("-f", given), *files)


@pytest.mark.skipif(not shutil.which("helm"), reason="needs Helm")
def test_helm_merges_the_options(tmp_path):
    installed = tmp_path / "installed.json"
    installed.write_text(
        '{"entryPolicy": {"quota_global": 1400, "session_per_guest": 60}}'
    )
    (tmp_path / "images.json").write_text("{}")
    options = ("-f", installed, "--set", "entryPolicy.quota_global=900")
    assert settings.merged_values("site", options) == {
        "entryPolicy": {"quota_global": 900, "session_per_guest": 60}
    }
    # Without a machine in front, the site keeps the names that it has.
    settings.main("site", tmp_path, *options)
    assert (tmp_path / "settings.json").read_text() == "{}"
    assert not (tmp_path / "objects.json").exists()


def test_release_refuses_unknown_names_before_merging(tmp_path, capsys):
    given = tmp_path / "site.yaml"
    given.write_text("moddels: {}\npage: {tittle: Wrong}\n")
    with pytest.raises(ValueError):
        settings.main("--check-site", "site", "-f", str(given))
    err = capsys.readouterr().err
    assert "Unknown setting" in err and "page: Unknown setting" in err
    assert "moddels (site.yaml: line 1)" in err
    assert "tittle (site.yaml: line 2)" in err
    assert "Wrong" not in err


def test_chart_faults_reach_the_operator_without_values():
    result = helm(
        "--set",
        "publicEntry.enabled=true,entry.origin=bad,operator.name=,"
        "logCleanupConfirmed=false,models.reranker.device=cpu",
    )
    advice = helm_errors.explain(result.stderr.encode())
    guide = Path("docs/guide/operations/messages.md").read_text()
    messages = [
        line.split("`")[1]
        for line in guide.splitlines()
        if line.startswith(("| `set operator.", "| `set logCleanup"))
    ]
    assert len(messages) == 2
    assert all(message in advice for message in messages)
    assert "entry.origin must be" in advice
    assert "models.reranker.device" in advice
    assert "bad" not in advice and "cpu" not in advice


@pytest.mark.parametrize(
    ("cause", "message"),
    [
        ("context deadline exceeded", "context deadline exceeded"),
        ("x509: certificate has expired", "certificate has expired"),
        ("connect: connection refused", "connection refused"),
        ("timed out waiting for the condition", "timed out waiting"),
    ],
)
def test_upgrade_reports_only_the_fixed_cause(
    monkeypatch, capsys, cause, message
):
    def failed(*args, **options):
        raise subprocess.CalledProcessError(
            1, args, stderr=f"Error: {cause} MARKER_MARKER".encode()
        )

    monkeypatch.setattr(subprocess, "run", failed)
    with pytest.raises(ValueError, match="helm upgrade failed"):
        release_commands._run("helm", (), "upgrade", (), timeout=30)
    assert capsys.readouterr().err.strip() == message
    assert (
        f"`{message}`" in Path("docs/guide/operations/messages.md").read_text()
    )


@pytest.mark.parametrize(
    ("options", "message"),
    [
        (
            "models.answer.model=MARKER_MARKER",
            "models.answer.model works",
        ),
        (
            "models.answer.api=openai,models.answer.model=MARKER_MARKER",
            "provider is empty",
        ),
        (
            "models.answer.address=http://example.org/MARKER_MARKER",
            "models.answer.address needs https://",
        ),
        (
            "models.answer.api=openai,models.answer.provider=Example,"
            "models.answer.model=MARKER_MARKER,"
            "models.answer.address=https://example.org:99999",
            "models.answer.address needs a port",
        ),
        (
            "models.summary.model=MARKER_MARKER",
            "models.summary: set api too.",
        ),
        ("requests.web.cpu=999000m", "requests.web.cpu is too high"),
        ("requests.rerankre.cpu=1", "requests names an unknown container"),
        ("limits.rerankre.cpu=1", "limits: Unknown setting rerankre."),
        (
            "refresh.files.pernight=1",
            "refresh.files: Unknown setting pernight.",
        ),
    ],
)
def test_chart_advice_keeps_values_private(options, message):
    result = helm("--set-string", options)
    advice = helm_errors.explain(result.stderr.encode())
    assert message in advice
    assert "MARKER_MARKER" not in advice and "999000m" not in advice


def test_release_cannot_override_the_selector(tmp_path):
    given = tmp_path / "site.yaml"
    given.write_text("nameOverride: depositarai-shadow")
    with pytest.raises(
        ValueError, match="nameOverride: the commands set this"
    ):
        settings.site_overrides("site", ["-f", given], install=False)


def test_release_checks_only_the_site_before_merging(tmp_path):
    given = tmp_path / "site.yaml"
    options = ("--check-site", "site", "-f", str(given))
    # A site without a listener can supply its own names.
    given.write_text(
        "prepared: true\n"
        "cutover: {nodeName: fixture, office: {tls: own}}\n"
        "inputs: {entryTLS: own, gatewaySettings: own, catalogDownload: c}\n"
        "images: {frontMachineListener: pin}\n"
    )
    settings.main(*options)
    with given.open("a") as file:
        file.write(
            "entry: {proxy: {precheck: true}}\n"
            "sourceRevision: null\n"
            "refresh: {enabled: false, slot: ''}\n"
            "inputChecksums: {public-edge: hash}\n"
        )
    with pytest.raises(ValueError) as error:
        settings.main(*options, "--set", "images.web=pin")
    for path in (
        "images.web",
        "inputs.gatewaySettings",
        "sourceRevision",
        "refresh.slot",
        "inputChecksums.public-edge",
    ):
        assert f"{path}: " in str(error.value)
    assert "pin" not in str(error.value)
    assert "entryTLS" not in str(error.value)


@pytest.mark.parametrize("preview", [False, True])
def test_release_names_only_retired_site_settings(tmp_path, capsys, preview):
    given = tmp_path / "site.yaml"
    given.write_text(
        "cutover: {nodeName: sensitive, enabled: true}\n"
        "entryPolicy: {tightened_quotas: {session_limit: 7}}\n"
    )
    stored = tmp_path / "values.json"
    stored.write_text('{"monitoring": false}')
    (tmp_path / "installed.json").write_text(stored.read_text())
    (tmp_path / "images.json").write_text("{}")
    options = ("-f", str(given))
    settings.main("--check-site", "site", *options)
    flag = ("--pull-only",) if preview else ()
    settings.main(*flag, "site", tmp_path, "-f", str(stored), *options)
    output = capsys.readouterr().out
    assert [line for line in output.splitlines() if "2027" in line] == [
        "cutover.nodeName: use placement.nodeName by 2027-03-31.",
        "cutover.enabled: remove by 2027-03-31.",
        "entryPolicy.tightened_quotas.session_limit: use "
        "entryPolicy.tightened_quotas.session_per_guest by 2027-03-31.",
    ]
    assert "sensitive" not in output
    assert "monitoring" not in output


@pytest.mark.parametrize("flags", [(), ("--pull-only",)])
def test_a_release_names_the_values_that_change(tmp_path, capsys, flags):
    revision = "a" * 40
    images = {"web": "web@old", "frontMachineListener": "edge@old"}
    installed = {
        "sourceRevision": revision,
        "images": images,
        "models": {"reranker": {"enabled": True}, "answer": {"model": "m"}},
        "operator": {"name": "Library", "email": "old@example.org"},
        "refresh": {"slot": "first"},
        # Another spelling of the same site changes nothing.
        "site": None,
        "monitoring": True,
        "requests": {"web": {"cpu": "1"}},
    }
    stored = tmp_path / "values.json"
    stored.write_text(json.dumps(installed))
    (tmp_path / "installed.json").write_text(json.dumps(installed))
    (tmp_path / "images.json").write_text('{"images": {"web": "web@new"}}')
    given = tmp_path / "site.yaml"
    options = ["site", tmp_path, "--set-string", f"sourceRevision={'b' * 40}"]
    options += ["-f", stored, "-f", given, "-f", tmp_path / "images.json"]

    def names():
        settings.main(*flags, *options)
        shown = capsys.readouterr().out
        assert "example.org" not in shown and "private" not in shown
        return shown.split("Values that change (names only):\n")[1].split()

    given.write_text("monitoringKeepsLogs: true\npage: {}\n")
    assert names() == ["none"]
    given.write_text(
        "models: {reranker: {enabled: false}, answer: null}\n"
        "operator: {email: new@example.org}\n"
        "images: {frontMachineListener: edge@new}\n"
        "inputs: {catalogDownload: private-claim}\n"
        "requests: {web: null}\n"
    )
    assert names() == [
        "images.frontMachineListener",
        "inputs.catalogDownload",
        "models.answer",
        "models.answer.model",
        "models.reranker.enabled",
        "operator.email",
        "requests.web",
        "requests.web.cpu",
    ]
    settings.show_values({"a": 1, "b": [0]}, {"a": True, "b": [False]})
    assert capsys.readouterr().out.split()[-2:] == ["a", "b"]


def test_old_options_are_written_with_new_names(tmp_path):
    name = tmp_path / "name"
    name.write_text("fixture")
    old = tmp_path / "old.yaml"
    old.write_text("monitoring: false")
    options = (
        "-f",
        old,
        "--set-file",
        f"cutover.nodeName={name}",
        "--set",
        "entryPolicy.session_limit=7",
    )
    normalized = tmp_path / "normalized.json"
    settings._release_values("site", tmp_path, options)
    assert json.loads(normalized.read_bytes()) == {
        "monitoringKeepsLogs": False,
        "placement": {"nodeName": "fixture"},
        "entryPolicy": {"session_per_guest": 7},
    }
    assert render("-f", normalized) == render(
        "--set",
        "monitoringKeepsLogs=false,placement.nodeName=fixture,"
        "entryPolicy.session_per_guest=7",
    )


def test_old_overrides_win_over_installed_values(tmp_path):
    proxy = {"clientFingerprints": ["a", "b"], "settings": {"x": 1, "y": 2}}
    installed = {
        "cutover": {"office": proxy},
        "entryPolicy": {"session_limit": 5, "quota_global": 300},
        "monitoring": False,
    }
    stored = tmp_path / "values.json"
    stored.write_text(json.dumps(installed))
    given = tmp_path / "given.yaml"
    given.write_text("entryPolicy:\n  session_limit: 7\n")
    sets = (
        "monitoring=true",
        "cutover.office.settings.y=3",
        "entry.proxy.clientFingerprints[0]=c",
    )
    options = ("-f", stored, "-f", given, "--set", ",".join(sets))
    assert settings._release_values("site", tmp_path, options) == {
        "entry": {
            "proxy": {
                "clientFingerprints": ["c", "b"],
                "settings": {"x": 1, "y": 3},
            }
        },
        "entryPolicy": {"session_per_guest": 7, "quota_global": 300},
        "monitoringKeepsLogs": True,
    }


def test_an_old_switch_leaves_the_table_that_has_its_name_now(tmp_path):
    place = {"namespace": "obs", "release": "metrics"}
    stored = tmp_path / "values.json"
    stored.write_text(json.dumps({"monitoring": place}))
    given = tmp_path / "given.yaml"
    given.write_text("monitoring: false\n")
    options = ("-f", stored, "-f", given)
    assert settings._release_values("site", tmp_path, options) == {
        "monitoring": place,
        "monitoringKeepsLogs": False,
    }


@pytest.mark.parametrize(
    ("installed", "sets"),
    [
        ({"monitoring": False, "monitoringKeepsLogs": True}, "a=1"),
        (
            {"monitoring": False},
            "monitoring=false,monitoringKeepsLogs=true",
        ),
    ],
)
def test_an_old_and_a_new_name_must_agree(tmp_path, installed, sets):
    stored = tmp_path / "values.json"
    stored.write_text(json.dumps(installed))
    options = ("-f", stored, "--set", sets)
    with pytest.raises(ValueError, match="monitoringKeepsLogs disagree"):
        settings._release_values("site", tmp_path, options)


def test_installed_values_move_before_new_overrides(tmp_path):
    previous = {
        "cutover": {
            "publicOrigin": "https://search.example.org",
            "nodeName": "fixture",
            "refreshSlot": "seed",
            "office": {"enabled": False, "settings": "old", "tls": "tls"},
            "gpuEnabled": True,
        },
        "monitoring": False,
        "sourceLogExpiryReady": True,
        "entryPolicy": {
            "session_limit": 7,
            "quota_individual_window_seconds": 7200,
            "tightened_quotas": {"session_limit": 4},
        },
        "placement": {"gpuNodeLabel": "gpu"},
        "refresh": {"user": "reader"},
    }
    installed = tmp_path / "installed.json"
    values = tmp_path / "values.json"
    for file in (installed, values):
        file.write_text(json.dumps(previous))
    options = (
        "-f",
        values,
        "--set",
        "entry.proxy.precheck=true,entryPolicy.session_per_guest=8",
        "--set-string",
        "refresh.slot=0123456789abcdef",
    )
    result = settings._release_values("site", tmp_path, options)
    expected = {
        "entry": {
            "origin": "https://search.example.org",
            "proxy": previous["cutover"]["office"] | {"precheck": True},
        },
        "placement": {"nodeName": "fixture", "gpuNodeLabel": "gpu"},
        "refresh": {"user": "reader", "slot": "0123456789abcdef"},
        "monitoringKeepsLogs": False,
        "logCleanupConfirmed": True,
        "entryPolicy": {
            "session_per_guest": 8,
            "quota_guest_window_seconds": 7200,
            "tightened_quotas": {"session_per_guest": 4},
        },
    }
    assert result == expected
    new = tmp_path / "new.json"
    new.write_text(json.dumps(expected))
    assert render("-f", tmp_path / "normalized.json") == render("-f", new)
    assert json.loads(installed.read_text()) == previous
    assert stored_slot(previous) == "seed"
    assert stored_slot(result) == "0123456789abcdef"


@pytest.mark.parametrize("flag", ["-f", "--values", "--values="])
def test_release_checks_each_file_before_helm(tmp_path, monkeypatch, flag):
    given = tmp_path / "site.yaml"
    given.write_text('models: {answer: {api: openai, "api": ollama}}\n')
    options = (
        [flag, str(given)] if flag != "--values=" else [flag + str(given)]
    )
    monkeypatch.setattr(
        release_commands, "_run", lambda *a, **kw: pytest.fail("Helm")
    )
    with pytest.raises(ValueError, match=r"site.yaml.*line 1.*api"):
        settings.main("--check-site", "site", *options)


def test_aliases_do_not_hide_duplicates_or_recurse(tmp_path):
    given = tmp_path / "site.yaml"
    given.write_text("page: &p\n  title: *p\n  title: other\n")
    with pytest.raises(ValueError, match=r"site.yaml.*line 3.*title"):
        settings.merged_values("site", ["-f", given])


def test_release_does_not_erase_the_refresh_switch():
    with pytest.raises(ValueError, match="refresh.enabled.*true or false"):
        settings.main("--check-site", "site", "--set", "refresh.enabled=null")


@pytest.mark.parametrize(
    "setting, field",
    [
        ("models: {reranker: {<<: {enabled: }}}", "models.reranker.enabled"),
        ("publicEntry: {enabled: }", "publicEntry.enabled"),
        ("monitoringKeepsLogs:", "monitoringKeepsLogs"),
    ],
)
def test_a_blank_switch_cannot_silently_change_the_default(
    tmp_path, setting, field
):
    given = tmp_path / "site.yaml"
    given.write_text(setting)
    with pytest.raises(ValueError, match=f"{field}.*true or false"):
        settings.site_overrides("site", ["-f", given], install=True)


def test_a_merge_can_replace_a_blank_answer(tmp_path):
    given = tmp_path / "site.yaml"
    given.write_text("models: {<<: {answer: }, answer: null}")
    values = settings.site_overrides("site", ["-f", given], install=True)
    assert "answer" not in values["models"]

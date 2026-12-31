"""The pages for visitors get what differs from site to site."""

import json
import re
from dataclasses import replace

import pytest

from depositarai.website_backend.app import create_app
from depositarai.website_backend.settings import REPOSITORY, WebSettings
from depositarai.website_backend.visitor_data import RecordSettings, switch
from tests.support.asgi_client import ASGITestClient
from tests.support.web_support import ORIGIN, SETTINGS, FakeUpstream

DAYS = {
    "questions_days": 200,
    "access_days": 30,
    "metrics_days": 395,
    "countries": True,
}
VARIABLES = {
    "WEB_ORIGIN": ORIGIN,
    "WEB_UPSTREAM": SETTINGS.upstream,
    "WEB_OPERATOR_NAME": "Example Operator",
    "WEB_OPERATOR_EMAIL": "privacy@example.test",
    "WEB_ANSWER_PROVIDER": "own",
    "WEB_SCOPE_PROVIDER": "own",
}


def settings(monkeypatch, **variables):
    for name, value in {**VARIABLES, **variables}.items():
        monkeypatch.setenv(name, value)
    return WebSettings.from_environment()


def shown(options):
    with ASGITestClient(create_app(options, FakeUpstream())) as client:
        reply = client.get("/trace-policy.json")
    assert reply.status_code == 200
    return reply.json()


def test_the_operator_reaches_the_page_and_the_consent(monkeypatch):
    options = settings(monkeypatch)
    operator = {"name": "Example Operator", "email": "privacy@example.test"}
    assert shown(options)["operator"] == operator
    with ASGITestClient(create_app(options, FakeUpstream())) as client:
        access = client.get(
            "/api/access",
            headers={"Accept": "application/json; depositar-access=3"},
        ).json()
    assert access["trace_policy"]["operator"] == operator
    without = settings(
        monkeypatch, WEB_OPERATOR_NAME="", WEB_OPERATOR_EMAIL=""
    )
    assert "operator" not in shown(without)


@pytest.mark.parametrize(
    ("own", "revision", "address"),
    (
        ("", "a" * 40, f"{REPOSITORY}/tree/{'a' * 40}"),
        ("", "development", REPOSITORY),
        ("https://code.example.org/x", "a" * 40, "https://code.example.org/x"),
    ),
)
def test_visitors_find_the_code_that_runs(monkeypatch, own, revision, address):
    options = settings(
        monkeypatch, WEB_SOURCE_CODE=own, SOURCE_REVISION=revision
    )
    with ASGITestClient(create_app(options, FakeUpstream())) as client:
        for method in ("GET", "HEAD"):
            reply = client.request(method, "/source")
            assert reply.status_code == 302
            assert reply.headers["location"] == address


def test_the_source_link_counts_as_a_page_visit():
    app = create_app(SETTINGS, FakeUpstream())
    assert app.audit.routes["/source"] == "static"


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("WEB_OPERATOR_NAME", ""),
        ("WEB_OPERATOR_NAME", "geheim\nx"),
        ("WEB_OPERATOR_EMAIL", ""),
        ("WEB_OPERATOR_EMAIL", "geheim"),
        ("WEB_OPERATOR_EMAIL", "geheim@example.test?subject=x"),
        ("WEB_ENTRY_KEEPS_ADDRESSES", "geheim"),
        ("WEB_MONITORING_KEEPS_LOGS", "geheim"),
        ("WEB_ANSWER_PROVIDER", "geheim\nx"),
        ("WEB_SCOPE_PROVIDER", " geheim"),
        ("WEB_SUMMARY_PROVIDER", "geheim\nx"),
        ("WEB_AI_SUMMARY", "geheim"),
        ("WEB_CATALOG_DOWNLOAD", "geheim"),
        ("WEB_PUBLIC_ENTRY", "geheim"),
        ("WEB_SHARING", "geheim"),
    ],
)
def test_a_wrong_setting_is_named_without_its_text(monkeypatch, name, value):
    with pytest.raises(ValueError, match=f"^{name}: expected ") as caught:
        settings(monkeypatch, **{name: value})
    assert not re.search("geheim", str(caught.value))


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("WEB_MONITORING", "WEB_MONITORING_KEEPS_LOGS"),
        ("WEB_CATALOG_FILE", "WEB_CATALOG_DOWNLOAD"),
    ],
)
def test_old_switches_must_agree_with_new_ones(old, new):
    assert not switch({old: "0"}, new, "1")
    assert not switch({old: "0", new: "0"}, new, "1")
    with pytest.raises(ValueError, match="disagree"):
        switch({old: "0", new: "1"}, new, "1")


@pytest.mark.parametrize("on", [False, True])
def test_the_page_learns_what_the_logs_contain(monkeypatch, on):
    options = settings(
        monkeypatch,
        DEPOSITAR_APP_EVENTS_RAW_TEXT=str(int(on)),
        WEB_ENTRY_KEEPS_ADDRESSES=str(int(on)),
        WEB_MONITORING_KEEPS_LOGS="0",
    )
    assert shown(options)["records"] == {
        "raw_questions": on,
        "addresses": on,
        "monitoring": None,
    }


@pytest.mark.parametrize(
    ("answer", "scope", "named"),
    [
        ("own", "own", {"answer": None, "scope": None}),
        ("Example", "own", {"answer": "Example", "scope": None}),
        ("own", "Example", {"answer": None, "scope": "Example"}),
        # An empty setting must not look like a model of the site itself.
        ("own", "", None),
        ("", "Example", None),
    ],
)
def test_the_page_learns_who_gets_the_questions(
    monkeypatch, answer, scope, named
):
    options = settings(
        monkeypatch, WEB_ANSWER_PROVIDER=answer, WEB_SCOPE_PROVIDER=scope
    )
    assert shown(options).get("ai_services") == named


@pytest.mark.parametrize(
    ("summary", "named"),
    [
        ("own", {"answer": "Example", "scope": None, "summary": None}),
        ("Other", {"answer": "Example", "scope": None, "summary": "Other"}),
        ("", None),
    ],
)
def test_the_page_learns_who_writes_the_summary(monkeypatch, summary, named):
    options = settings(
        monkeypatch,
        WEB_ANSWER_PROVIDER="Example",
        WEB_SUMMARY_PROVIDER=summary,
    )
    assert shown(options).get("ai_services") == named


@pytest.mark.parametrize("path", ["/trace-policy.json", "/api/access"])
def test_both_pages_learn_what_the_site_lacks(monkeypatch, path):
    def features(options):
        with ASGITestClient(create_app(options, FakeUpstream())) as client:
            reply = client.get(path)
        assert reply.status_code == 200
        value = reply.json()
        return value.get("trace_policy", value).get("features")

    # Pages that are already open refuse a field that they don't know.
    assert features(settings(monkeypatch)) is None
    everything = {
        "ai_summary": True,
        "catalog_file": True,
        "public_entry": True,
        "sharing": True,
    }
    for name in everything:
        with monkeypatch.context() as patch:
            options = settings(patch, **{f"WEB_{name.upper()}": "0"})
            assert features(options) == {**everything, name: False}


@pytest.mark.parametrize(
    "place",
    [
        {"class": "a.B", "services": ["own", "maps"]},
        {"mcp": "maps", "tool": "find", "purpose": "Find a place."},
    ],
)
@pytest.mark.parametrize(
    ("answer", "providers"),
    [("own", ["Example Maps"]), ("Example", ["Example", "Example Maps"])],
)
def test_the_page_learns_who_gets_data_from_an_agent(
    monkeypatch, tmp_path, answer, providers, place
):
    title = {"zh": "地點", "en": "Places"}
    agent = {"title": title, "when": "Where?", "prompt": "Find it."}
    maps = {"provider": "Example Maps", "address": "https://maps.example"}
    own = {"provider": "own", "address": "http://10.0.0.27:80"}
    file = tmp_path / "extensions.json"
    extensions = {
        "services": {
            "maps": maps,
            "own": own,
            "unused": {**maps, "provider": "Unused"},
        },
        "tools": {
            "place": place,
            "other": {"class": "a.C", "services": ["own", "unused"]},
        },
        "agents": {"places": {**agent, "tools": ["place", "catalog_search"]}},
    }
    file.write_text(json.dumps(extensions))
    options = settings(
        monkeypatch, WEB_ANSWER_PROVIDER=answer, WEB_EXTENSIONS_FILE=str(file)
    )
    row = {"title": title, "providers": providers}
    assert shown(options)["agents"] == [row]
    file.write_text("{}")
    assert "agents" not in shown(settings(monkeypatch))


def test_the_page_and_the_journal_accept_the_same_records(tmp_path):
    path = tmp_path / "records.json"
    records = RecordSettings(monitoring_file=path)
    full = json.dumps(DAYS).encode().ljust(1024)
    for data, expected in ((full, DAYS), (full + b" ", None)):
        path.write_bytes(data)
        assert records.public().get("monitoring") == expected
        assert records.public(data).get("monitoring") == expected


def test_the_page_follows_the_days_of_the_monitoring(tmp_path):
    path = tmp_path / "records.json"
    records = RecordSettings(monitoring_file=path)
    options = replace(SETTINGS, records=records)
    with ASGITestClient(create_app(options, FakeUpstream())) as client:

        def monitoring():
            return client.get("/trace-policy.json").json()["records"]

        # A site that has never updated its monitoring keeps logs too, so the
        # reply must not say that there is no monitoring.
        assert "monitoring" not in monitoring()
        for content in (
            "",
            "{}",
            json.dumps({**DAYS, "access_days": 0}),
            json.dumps(DAYS).ljust(1024) + "x",
        ):
            path.write_text(content)
            assert "monitoring" not in monitoring()
        path.write_text(json.dumps({**DAYS, "later": 1}))
        assert monitoring()["monitoring"] == DAYS
        path.write_text(json.dumps({**DAYS, "questions_days": 7}))
        assert monitoring()["monitoring"]["questions_days"] == 7

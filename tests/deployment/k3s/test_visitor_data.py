"""The charts tell the website what differs from site to site."""

import json

import pytest

from depositarai.api.conversation.wire.agent_settings import ONE_LINE
from depositarai.operations.shared import kubernetes_yaml
from depositarai.website_backend.visitor_data import (
    EMAIL,
    MONITORING_FILE,
    Operator,
    RecordSettings,
    read_features,
    read_services,
)
from tests.deployment.k3s.test_chart import CHART, NAMESPACE, helm
from tests.deployment.k3s.test_models import SITE, outside, setting
from tests.deployment.k3s.test_my_site import START
from tests.deployment.observability.test_chart import render as monitoring

OLLAMA = "http://ollama.models.svc:11434/v1"
SWITCHES = (
    "DEPOSITAR_APP_EVENTS_RAW_TEXT",
    "WEB_ENTRY_KEEPS_ADDRESSES",
    "WEB_MONITORING_KEEPS_LOGS",
)


def rendered(result):
    assert result.returncode == 0, result.stderr
    return [item for item in kubernetes_yaml.objects(result.stdout) if item]


def website(*options):
    """Return the volumes and the container of the website."""
    [pod] = [
        item["spec"]["template"]["spec"]
        for item in rendered(helm(*options))
        if (item["kind"], item["metadata"]["name"]) == ("Deployment", "web")
    ]
    [container] = pod["containers"]
    variables = {item["name"]: item["value"] for item in container["env"]}
    return pod["volumes"], container, variables


def records(*options):
    return [
        item
        for item in rendered(monitoring(*options))
        if item["metadata"]["name"] == "monitoring-records"
    ]


@pytest.mark.parametrize(
    "name", ["張\u3000三", "O'Neil {{ .Values.site }}", "x" * 120]
)
def test_the_website_learns_who_runs_the_site(name):
    _, _, variables = website("--set-string", f"operator.name={name}")
    assert variables["WEB_OPERATOR_NAME"] == name
    assert variables["WEB_OPERATOR_EMAIL"] == "privacy@example.test"
    # The website must start with every name that Helm accepts.
    assert Operator(name, "privacy@example.test").name == name


@pytest.mark.parametrize(
    "name", ["Ann\tLab", "Ann\nLab", "Ann\x85Lab", " Ann", "Ann ", "x" * 121]
)
def test_helm_and_the_website_refuse_the_same_names(name):
    refused = helm("--set-string", f"operator.name={name}")
    assert "/operator/name" in refused.stderr
    with pytest.raises(ValueError, match="^WEB_OPERATOR_NAME: "):
        Operator(name, "privacy@example.test")


@pytest.mark.parametrize(
    ("options", "starts"),
    [
        (("--set-string", "operator.name="), False),
        (("--set-string", "operator.email="), False),
        ((*START, "--set-string", "operator.email="), False),
        ((*START, "--set-string", "operator.name=,operator.email="), True),
    ],
)
def test_only_a_site_without_a_public_entry_can_hide_it(options, starts):
    result = helm(*options)
    assert (result.returncode == 0) is starts, result.stderr
    assert starts or "set operator.name and operator.email" in result.stderr


@pytest.mark.parametrize(
    ("options", "starts"),
    [
        ((), False),
        (START, True),
        ((*START, "--set", "rawQuestionEvents=true"), False),
    ],
)
def test_a_site_with_visitors_confirms_that_old_logs_go(options, starts):
    result = helm("--set", "logCleanupConfirmed=false", *options)
    assert (result.returncode == 0) is starts, result.stderr
    assert starts or "set logCleanupConfirmed=true" in result.stderr
    assert starts or "visitor-data.md#set-up-the-deletion" in result.stderr


def test_the_chart_and_the_website_have_the_same_checks():
    schema = json.loads((CHART / "values.schema.json").read_text())
    operator = schema["properties"]["operator"]["properties"]
    names = schema["definitions"]
    for field, check in (
        (names["name"], ONE_LINE),
        (operator["email"], EMAIL),
    ):
        pattern = f"^({check.pattern})?$".replace("(?:", "(")
        assert field["pattern"] == pattern
    same = "#/definitions/name"
    assert operator["name"]["$ref"] == same
    assert names["languageModel"]["properties"]["provider"]["$ref"] == same
    refused = helm("--set-string", "operator.email=somebody")
    assert "/operator/email" in refused.stderr


@pytest.mark.parametrize(
    ("options", "named"),
    [
        ((), {"answer": None, "scope": None}),
        # Our own model on another machine is still ours.
        (
            setting("answer", address="http://ollama.models.svc:11434"),
            {"answer": None, "scope": None},
        ),
        (
            outside("scope", address=OLLAMA, provider="own"),
            {"answer": None, "scope": None},
        ),
        (
            outside("answer", provider="O'Neil {{ .Values.site }}"),
            {"answer": "O'Neil {{ .Values.site }}", "scope": None},
        ),
        # A service in the cluster can pass the questions on.
        (
            outside("scope", address=OLLAMA),
            {"answer": None, "scope": "Example"},
        ),
        # The answer model does the subject check.
        (
            setting("scope", use="answer"),
            {"answer": None, "scope": None},
        ),
        (
            (*outside("answer"), *setting("scope", use="answer")),
            {"answer": "Example", "scope": "Example"},
        ),
        (
            outside("summary", provider="O'Neil {{ .Values.site }}"),
            {
                "answer": None,
                "scope": None,
                "summary": "O'Neil {{ .Values.site }}",
            },
        ),
        (
            (
                *outside("answer"),
                *outside("summary", address=OLLAMA, provider="own"),
            ),
            {"answer": "Example", "scope": None, "summary": None},
        ),
    ],
)
def test_the_website_learns_who_gets_the_questions(options, named):
    _, _, variables = website(*options)
    assert read_services(variables) == {"ai_services": named}


@pytest.mark.parametrize("role", ["answer", "scope", "summary"])
@pytest.mark.parametrize(
    ("provider", "reason"),
    [("", "but provider is empty"), ("own", "provider can't be own")],
)
def test_a_service_outside_needs_a_name(role, provider, reason):
    refused = helm(*outside(role, provider=provider))
    assert refused.returncode != 0
    assert reason in refused.stderr


@pytest.mark.parametrize(
    ("option", "values"),
    [
        ("logCleanupConfirmed=true", ("0", "0", "1")),
        (
            "rawQuestionEvents=true,logCleanupConfirmed=true",
            ("1", "0", "1"),
        ),
        ("entryPolicy.observability_access=true", ("0", "1", "1")),
        ("entryPolicy.observability_access=false", ("0", "0", "1")),
        ("monitoringKeepsLogs=false", ("0", "0", "0")),
        # The monitoring still has the addresses from before.
        (
            "publicEntry.enabled=false,entryPolicy.observability_access=true",
            ("0", "1", "1"),
        ),
    ],
)
def test_the_website_learns_what_the_logs_keep(option, values):
    _, _, variables = website("--set", option)
    assert tuple(variables[name] for name in SWITCHES) == values


def lacking(*options):
    _, _, variables = website(*options)
    found = read_features(variables).get("features", {})
    return {name for name, present in found.items() if not present}


@pytest.mark.parametrize(
    ("options", "lacks"),
    [
        ((), set()),
        (("--set", "models.reranker.enabled=false"), {"ai_summary"}),
        (("--set-string", "inputs.catalogDownload="), {"catalog_file"}),
        (("--set", "inputs.catalogDownload=null"), {"catalog_file"}),
        (
            (
                "--set",
                "publicEntry.enabled=false,entry.proxy.enabled=false",
            ),
            {"public_entry"},
        ),
        (("--set", "sharedSearches.enabled=false"), {"sharing"}),
    ],
)
def test_the_website_learns_what_the_site_lacks(options, lacks):
    assert lacking(*SITE, *options) == lacks


def test_a_literal_site_reports_its_search_without_providers():
    _, _, variables = website(*SITE, "--set", "models.answer=null")
    assert read_services(variables) == {}
    features = read_features(variables)["features"]
    assert features["literal_search"]
    assert not features["ai_summary"]
    assert not features["sharing"]


def test_a_site_starts_with_few_features():
    # The fixture names a volume with the file.
    assert lacking(*START) == {"ai_summary", "public_entry", "sharing"}


def test_the_website_reads_the_days_that_the_monitoring_writes(tmp_path):
    [written] = records(
        "--set-string",
        f"productNamespace={NAMESPACE}",
        "--set",
        "questionLogs.retentionDays=200,access.retentionDays=30,collectCountry=true",
    )
    volumes, container, _ = website()
    [mount] = [
        m for m in container["volumeMounts"] if m["name"] == "monitoring"
    ]
    [volume] = [v for v in volumes if v["name"] == "monitoring"]
    assert volume["configMap"] == {
        "name": written["metadata"]["name"],
        "optional": True,
    }
    assert mount["readOnly"]
    assert mount["mountPath"] == str(MONITORING_FILE.parent)
    assert written["metadata"]["namespace"] == NAMESPACE
    path = tmp_path / MONITORING_FILE.name
    path.write_text(written["data"][path.name])
    assert RecordSettings(monitoring_file=path).public()["monitoring"] == {
        "questions_days": 200,
        "access_days": 30,
        "metrics_days": 395,
        "countries": True,
    }


def test_days_that_are_text_reach_the_website_as_numbers(tmp_path):
    options = [
        f"{layer}.retentionDays={days}"
        for layer, days in (
            ("questionLogs", 200),
            ("access", 30),
            ("metrics", 90),
        )
    ]
    [written] = records("--set-string", ",".join(options))
    path = tmp_path / MONITORING_FILE.name
    path.write_text(written["data"][path.name])
    shown = RecordSettings(monitoring_file=path).public()["monitoring"]
    assert [*shown.values()][:3] == [200, 30, 90]


def test_the_journal_and_the_page_only_read_public_monitoring_fields():
    data = {
        "questions_days": 1,
        "access_days": 2,
        "metrics_days": 3,
        "countries": False,
    }
    settings = RecordSettings()
    extra = json.dumps({**data, "later": "private"}).encode()
    assert settings.public(extra)["monitoring"] == data
    for wrong in (
        {"questions_days": True},
        {"metrics_days": 0},
        {"countries": 0},
    ):
        raw = json.dumps({**data, **wrong}).encode()
        assert "monitoring" not in settings.public(raw)


def test_a_monitoring_without_logs_says_nothing_about_them():
    assert records("--set", "collectLogs=false") == []

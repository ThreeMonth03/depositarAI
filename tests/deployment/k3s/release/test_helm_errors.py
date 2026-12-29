"""An error of Helm becomes advice, without the values of the site."""

import subprocess
from pathlib import Path

import pytest

from depositarai.operations.deployment.release import (
    commands as release_commands,
)
from depositarai.operations.deployment.release import helm_errors
from depositarai.operations.deployment.release.helm_errors import GET_HELM
from tests.deployment.k3s.chart.render import helm


def test_chart_faults_reach_the_operator_without_values():
    result = helm(
        "--set",
        "publicEntry.enabled=true,entry.origin=bad,operator.name=,"
        "logCleanupConfirmed=false,models.reranker.device=0\\,1",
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
    assert "bad" not in advice and "0,1" not in advice


@pytest.mark.parametrize(
    ("cause", "message"),
    [
        ("context deadline exceeded", "context deadline exceeded"),
        ("x509: certificate has expired", "certificate has expired"),
        ("connect: connection refused", "connection refused"),
        ("timed out waiting for the condition", "timed out waiting"),
        (
            "UPGRADE FAILED: resource StatefulSet/site/session-redis not "
            "ready. status: Failed, message: 1 pods have failed",
            "not ready. status: Failed",
        ),
        (
            "unknown flag: --server-side",
            f"Helm doesn't know an option of this version. {GET_HELM}",
        ),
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
            "models.answer.address="
            "https://example.org/MARKER_MARKER/chat/completions",
            "models.answer.address: leave out /chat/completions at the end",
        ),
        (
            "models.answer.temperature=MARKER_MARKER",
            "models.answer.temperature: use `none`, or leave it empty.",
        ),
        (
            "page.language=MARKER_MARKER",
            "page.language: use `en` or `zh-TW`.",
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
        (
            "site.fields.notes=extras.MARKER_MARKER b",
            "site.fields.notes: use one to five names separated by dots",
        ),
        (
            "site.fields.notes={notes,a..MARKER_MARKER}",
            "site.fields.notes: use one to five names separated by dots",
        ),
        ("site.filter=MARKER_MARKER", "site.filter: use one part such as"),
        ("site.fitler=MARKER_MARKER", "site: Unknown setting fitler."),
        (
            "publicEntry.enabled=MARKER_MARKER",
            "publicEntry.enabled: use true or false.",
        ),
    ],
)
def test_chart_advice_keeps_values_private(options, message):
    result = helm("--set-string", options)
    advice = helm_errors.explain(result.stderr.encode())
    assert message in advice
    assert "invalid setting" not in advice
    assert "MARKER_MARKER" not in advice and "999000m" not in advice


def test_the_advice_names_a_container_of_the_site():
    # The schema doesn't list the containers. The chart does.
    reason = b"at '/requests/antibot/cpu': invalid value"
    assert "requests.antibot.cpu:" in helm_errors.explain(reason)


def test_only_messages_of_our_chart_are_repeated():
    """Other texts of Helm can contain a value of the site."""
    error = "Error: execution error at (depositarai/templates/workloads.yaml"
    # The first line of this template gives no message. The other is no line.
    for line in (1, 99999):
        advice = helm_errors.explain(f"{error}:{line}:1): MARKER".encode())
        assert advice == "Helm rejected the settings. Check site.yaml."


def test_a_name_from_the_settings_stays_private():
    result = helm("--set-string", "requests.MARKER_MARKER.cpu=none")
    advice = helm_errors.explain(result.stderr.encode())
    assert "requests: invalid setting." in advice
    assert "MARKER_MARKER" not in advice

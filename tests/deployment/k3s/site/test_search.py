"""The command shows whether visitors get results and summaries."""

import json
import subprocess

import pytest

from depositarai.operations import cli
from depositarai.operations.deployment import site as site_report

from .stand_in_site import SECRET, report


def test_literal_search_has_no_summary_even_with_reranker_defaults(
    site, capsys, monkeypatch
):
    site.install = False
    original = site.helm

    def values(words):
        result = original(words)
        if "values" in words:
            del result["models"]["answer"]
        return result

    monkeypatch.setattr(site, "helm", values)
    site.literal = True
    site.health = {
        "web-nginx": True,
        "opensearch-search": True,
        "filtered-embedding": True,
        "reranker": True,
    }
    data = report(capsys)
    assert data["summaries"] is False
    assert data["health"]["literal_search"] is True
    assert data["health"]["reranker"] is False
    assert cli.main(["site"]) == 0
    out = capsys.readouterr().out
    assert "Search: words, meaning (literal search)" in out
    assert "Summary: off (models.answer: null)" in out


@pytest.mark.parametrize(
    ("mode", "denied", "expected"),
    [
        ("manual", False, "manual"),
        ("automatic", False, "automatic"),
        (None, False, "automatic"),
        (SECRET, False, None),
        ("manual", True, None),
    ],
)
def test_summary_mode_uses_the_entry_read(
    site, capsys, mode, denied, expected
):
    site.install = False
    site.health.update(reranker=True, **{"opensearch-search": True})
    site.deny_switch = denied
    if mode:
        site.switch["summary"] = mode
    data = report(capsys)
    assert data["summary_mode"] == expected
    assert data["entry"] == (None if denied else "closed")
    assert site.switch_reads == 1
    assert cli.main(["site"]) == 0
    out = capsys.readouterr().out
    assert SECRET not in out and site.switch_reads == 2
    line = out.split("Summary: ")[1].splitlines()[0]
    assert line.endswith(site_report.SUMMARY_MODES[expected or "unknown"])


def test_private_site_reads_summary_mode_too(site, capsys):
    site.switch["summary"] = "manual"
    data = report(capsys)
    assert data["entry"] == "private"
    assert data["summary_mode"] == "manual"
    assert site.switch_reads == 1


def test_status_uses_the_serving_pods_without_asking_models(site, capsys):
    site.install = False
    site.health = {
        "web": True,
        "web-nginx": True,
        "opensearch-search": True,
        "filtered-embedding": True,
        "reranker": False,
    }
    assert cli.main(["site"]) == 0
    out, err = capsys.readouterr()
    assert not err and SECRET not in out
    assert "Site: reachable" in out
    assert "Search: words, meaning" in out
    assert "Summary: off" in out and "models.reranker" in out


def test_an_unreadable_route_cannot_prove_a_search(site, capsys):
    site.deny_pods = True
    assert cli.main(["site"]) == 0
    out = capsys.readouterr().out
    assert "Site: Unknown" in out
    assert "Search: Unknown" in out
    assert "Summary: Unknown" in out


def test_unready_api_reports_only_the_fixed_embedding_error(
    site, capsys, monkeypatch
):
    run = site.run

    def unready(args, **kwargs):
        if "logs" in args:
            log = f"{SECRET}\nnot ready: catalog_embedding_mismatch\n"
            return subprocess.CompletedProcess(args, 0, log.encode())
        result = run(args, **kwargs)
        if "pods" in args:
            rows = json.loads(result.stdout)
            pod = rows["items"][0]
            pod["metadata"]["name"] = "api-1"
            pod["status"]["conditions"][0]["status"] = "False"
            result.stdout = json.dumps(rows).encode()
        return result

    monkeypatch.setattr(subprocess, "run", unready)
    data = report(capsys)
    assert data["health"]["api"] is False
    assert data["health"]["api_error"] == "catalog_embedding_mismatch"
    assert SECRET not in json.dumps(data)


def test_words_only_and_the_live_reranker_setting(site, capsys):
    site.health = {
        "web-nginx": True,
        "opensearch-search": True,
        "filtered-embedding": False,
        "reranker": True,
    }
    assert cli.main(["site"]) == 0
    out = capsys.readouterr().out
    assert "Search: words. Check filtered-embedding." in out
    assert "Summary: off (models.reranker.enabled=false)" in out


def test_unavailable_search_blocks_summary_even_with_reranker(site, capsys):
    site.install = False
    site.health = {
        "web-nginx": True,
        "opensearch-search": False,
        "reranker": True,
    }
    assert cli.main(["site"]) == 0
    out = capsys.readouterr().out
    assert "Search: unavailable" in out
    assert "Summary: unavailable (models.reranker.enabled=true)" in out


@pytest.mark.parametrize(
    ("first", "second", "search"),
    [
        (True, True, "words, meaning Unknown, reranker\n"),
        (False, True, "words, meaning Unknown, reranker. Check reranker.\n"),
        (True, False, "words, meaning Unknown, reranker. Check reranker-2.\n"),
        (True, None, "words, meaning Unknown, reranker. Check reranker-2.\n"),
        (False, False, "words, meaning Unknown\n"),
    ],
)
def test_site_names_the_copy_of_the_reranker_that_is_not_ready(
    site, capsys, first, second, search
):
    site.install = False
    site.model_env["SEARCH_API_RERANKER_COPIES"] = "2"
    site.health.update({"opensearch-search": True, "reranker": first})
    if second is not None:
        site.health["reranker-2"] = second
    assert report(capsys)["health"]["reranker"] is (first or bool(second))
    assert cli.main(["site"]) == 0
    assert f"Search: {search}" in capsys.readouterr().out


def test_ready_reranker_and_unknown_embedding(site, capsys):
    site.install = False
    site.health.update(reranker=True, **{"opensearch-search": True})
    assert cli.main(["site"]) == 0
    out = capsys.readouterr().out
    assert "Site: Unknown" in out
    assert "Search: words, meaning Unknown, reranker" in out
    assert "Summary: on (models.reranker.enabled=true)" in out


@pytest.mark.parametrize("web, expected", [(False, False), (None, None)])
def test_nginx_alone_cannot_serve_the_website(site, capsys, web, expected):
    site.health["web-nginx"] = True
    if web is not None:
        site.health["web"] = web
    assert report(capsys)["health"]["website"] is expected
    assert cli.main(["site"]) == 0
    out = capsys.readouterr().out
    assert "Site: reachable" not in out
    if web is False:
        assert "Check web." in out


@pytest.mark.parametrize("model", ["answer-model", "scope-model"])
def test_unready_model_is_named_for_its_task(site, capsys, model):
    site.install = False
    site.health.update(
        {"opensearch-search": True, "reranker": True, model: False}
    )
    assert cli.main(["site"]) == 0
    out = capsys.readouterr().out
    search, summary = out.split("Summary: ")
    summary = summary.splitlines()[0]
    assert model in search
    if model == "answer-model":
        assert model in summary
        assert "on (" not in summary
    else:
        assert model not in summary


def test_the_question_model_is_named_when_it_is_not_ready(site, capsys):
    site.install = False
    site.model_env["SEARCH_API_QUESTION_API"] = "ollama"
    for ready in (False, True):
        site.health["question-model"] = ready
        health = report(capsys)["health"]
        assert (health["question"], health["answer"]) == (ready, True)
        assert ("question-model" in site_report._search(health)) != ready


def test_the_report_does_not_guess_the_readiness_of_a_service(site, capsys):
    site.install = False
    site.health["answer-model"] = True
    assert "question" not in report(capsys)["health"]
    site.model_env = {
        "SEARCH_API_QUESTION_API": "openai",
        "SEARCH_API_QUESTION_ADDRESS": "http://reader.models.svc/v1",
    }
    health = report(capsys)["health"]
    assert health["question"] is None
    assert health["answer"] is True


def test_separate_summary_and_shared_scope(site, capsys):
    site.install = False
    site.health.update(
        {"opensearch-search": True, "reranker": True, "answer-model": False}
    )
    site.model_env = {
        "SEARCH_API_SCOPE_USE": "answer",
        "SEARCH_API_SUMMARY_ADDRESS": "https://example.org/v1",
    }
    assert cli.main(["site"]) == 0
    out = capsys.readouterr().out
    search, summary = out.split("Summary: ")
    summary = summary.splitlines()[0]
    assert "answer-model" in search
    assert "scope-model" not in search
    assert "answer-model" not in summary
    assert "Unknown" in summary

"""Exercise the operator command with a simulated cluster and API."""

import io
import json
import sys
from types import SimpleNamespace
from typing import get_args

import pytest

from depositarai.api.conversation.wire.turn_replies import Reason
from depositarai.operations import cli
from depositarai.operations.deployment.refresh import cluster
from depositarai.operations.deployment.refresh.explain import _WITHOUT_SEARCH
from depositarai.transport.http import HTTPResponse
from tests.support.dataset_fixtures import KEY
from tests.support.private_files import private_text

ADDRESS = "192.0.2.3"


@pytest.fixture
def site(tmp_path, monkeypatch):
    key = private_text(tmp_path / "key", KEY)
    config = tmp_path / "refresh-settings.json"
    config.write_text(
        json.dumps({"kubeconfig": "config", "api_key": str(key)})
    )
    site = SimpleNamespace(
        config=str(config),
        calls=[],
        requests=[],
        status=200,
        reply={"reason": "page", "rank": 7, "limit": 5},
    )

    def run(command, **options):
        site.calls.append((command, options))
        service = {"spec": {"clusterIP": ADDRESS}}
        return SimpleNamespace(stdout=json.dumps(service).encode())

    def send(_transport, request, **_options):
        site.requests.append(request)
        return HTTPResponse(
            site.status, (), json.dumps(site.reply).encode(), request.url
        )

    monkeypatch.setattr(cluster.subprocess, "run", run)
    monkeypatch.setattr(cluster.UrllibTransport, "send", send)
    return site


def run(site, question="private words"):
    return cli.main(
        [
            "explain-search",
            site.config,
            "--question",
            question,
            "--dataset",
            "rain",
        ]
    )


def answer(capsys):
    """Leave out the line that says how this search differs."""
    first, rest = capsys.readouterr().out.split("\n", 1)
    assert "today's date" in first and "earlier filters" in first
    return rest


@pytest.mark.parametrize("question", ["private words", "-"])
def test_only_the_body_carries_the_question(
    site, question, capsys, caplog, monkeypatch
):
    monkeypatch.setattr(sys, "stdin", io.StringIO("private words\n"))
    assert run(site, question) == 0
    [(command, options)] = site.calls
    assert command[-5:] == ["get", "service", "conversation-api", "-o", "json"]
    assert options["input"] is None
    assert "private words" not in str(command)
    [request] = site.requests
    assert request.method == "POST"
    assert request.url == f"http://{ADDRESS}:8000/v1/explain-search"
    assert dict(request.headers)["Authorization"] == "Bearer " + KEY
    assert json.loads(request.body) == {
        "query": "private words",
        "dataset": "rain",
    }
    output = capsys.readouterr()
    assert "7" in output.out and "5" in output.out
    for private in ("private words", KEY):
        assert private not in output.out + output.err + caplog.text


@pytest.mark.parametrize("status", [429, 401, 503, 200])
def test_failure_never_prints_the_body(site, status, capsys):
    site.status = status
    site.reply = {"reason": "private words", "key": KEY}
    assert run(site) != 0
    output = capsys.readouterr()
    message = output.out + output.err
    assert "private words" not in message and KEY not in message
    assert ("busy" in message) == (status == 429)
    assert len(site.requests) == 1


def test_publisher_exclusion_names_the_field(site, capsys):
    site.reply = {"reason": "condition", "condition": "publisher"}
    assert run(site) == 0
    assert answer(capsys) == (
        "Excluded by publisher. Check the publisher's metadata.\n"
    )


def test_a_question_without_a_search_names_the_reason(site, capsys):
    site.reply = {"reason": "no_search", "outcome": "off_topic"}
    assert run(site) == 0
    assert answer(capsys) == (
        "No search ran (off_topic). The site saw no question about data.\n"
    )
    site.reply["outcome"] = "private words"
    assert run(site) == 0
    assert answer(capsys) == "No search ran.\n"


def test_the_count_prefix_also_identifies_a_page(site, capsys):
    site.reply = {"reason": "newest", "outcome": "catalog_count"}
    assert run(site) == 0
    assert answer(capsys).startswith("The site counted datasets. Outside")


@pytest.mark.parametrize(
    ("status", "sentence"),
    [
        ("ok", "The site counted datasets."),
        (
            "clarification_required",
            "The site couldn't count this and asked for other words.",
        ),
    ],
)
def test_a_count_that_failed_is_not_called_a_count(
    site, capsys, status, sentence
):
    site.reply = {
        "reason": "no_search",
        "outcome": "catalog_count",
        "status": status,
    }
    assert run(site) == 0
    assert answer(capsys) == (f"No search ran (catalog_count). {sentence}\n")


def test_each_reason_without_a_search_has_a_sentence():
    # A plain search is a search, and a new question has no earlier one.
    others = {"none", "plan_unavailable", "earlier_search"}
    assert set(get_args(Reason)) - others == set(_WITHOUT_SEARCH)


def test_untrusted_condition_is_never_printed(site, capsys):
    site.reply = {"reason": "condition", "condition": "private words"}
    assert run(site) != 0
    assert "private words" not in capsys.readouterr().out


@pytest.mark.parametrize("checked", [40, 60])
def test_each_form_explains_its_own_cut_before_the_numbers(
    site, capsys, checked
):
    site.reply = {
        "reason": "candidate",
        "rank": 42,
        "limit": 40,
        "list_limit": 20,
        "checked": checked,
        "joined_limit": 40,
        "forms": [
            {
                "form": "original",
                "reason": "list_cut",
                "words": ["雨量"],
                "matched": [],
                "bm25": 21,
                "vector": None,
            },
            {
                "form": "translation",
                "reason": "candidate",
                "words": ["rain"],
                "matched": ["rain"],
                "bm25": None,
                "vector": 11,
            },
        ],
    }
    assert run(site) == 0
    output = answer(capsys)
    assert output.index("joined") < output.index("42")
    assert output.index("list") < output.index("21")
    assert "雨量" in output and "rain" in output
    assert "first 20 to a joined list of 40" in output
    assert f"read {checked}." in output
    assert "of these in the record: none" in output
    assert "rank by words 21, by meaning none" in output
    assert "rank by words none, by meaning 11" in output
    assert "Below the list cut" in output
    assert "Check the title" not in output


def test_the_joined_rank_only_appears_if_it_differs(site, capsys):
    site.reply.update(
        rank=1,
        joined_rank=1,
        list_limit=20,
        checked=40,
        joined_limit=40,
        forms=[
            {
                "form": "original",
                "reason": "page",
                "words": ["rain"],
                "matched": ["rain"],
                "bm25": 1,
                "vector": None,
            }
        ],
    )
    assert run(site) == 0
    assert "Rank in the joined list" not in answer(capsys)
    site.reply["joined_rank"] = 2
    assert run(site) == 0
    assert "Rank in the joined list 2" in answer(capsys)


@pytest.mark.parametrize(
    ("flag", "prefix"),
    [("plain", "Plain search."), ("fallback", "Reranking failed.")],
)
def test_a_search_that_lost_a_model_says_so_first(site, capsys, flag, prefix):
    site.reply[flag] = True
    assert run(site) == 0
    assert answer(capsys).startswith(prefix + " Beyond the page.")


def test_the_largest_public_rank_is_printed(site, capsys):
    site.reply["rank"] = 9999
    assert run(site) == 0
    assert "Rank 9999" in answer(capsys)


@pytest.mark.parametrize("rank", [0, True, 10000])
def test_only_public_ranks_can_be_printed(site, capsys, rank):
    site.reply["rank"] = rank
    assert run(site) != 0
    assert "Rank " not in answer(capsys)


def test_untrusted_words_cannot_write_to_the_terminal(site, capsys):
    site.reply.update(
        list_limit=20,
        checked=40,
        joined_limit=40,
        forms=[
            {
                "form": "original",
                "reason": "page",
                "words": ["\x1b[2J"],
                "matched": [],
                "bm25": 1,
                "vector": None,
            }
        ],
    )
    assert run(site) != 0
    assert "\x1b" not in capsys.readouterr().out


def test_unreadable_settings_stop_before_the_cluster(site, capsys):
    site.config = "missing"
    assert run(site) != 0
    assert "settings" in capsys.readouterr().out
    assert not site.calls and not site.requests

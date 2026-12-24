"""Check the rules for the text of a pull request."""

import json
from typing import Any

import pytest

from scripts.ci.github import contribution

OURS = "ThreeMonth03/depositarAI"
GOOD = """## Issue
Closes #7
Related to #8

## Motivation
Why.

## Method
How.

## Results
What.
"""


def commit(login: str | None = contribution.BOT, verified=True):
    return {
        "sha": "a" * 40,
        "author": {"login": login} if login else None,
        "commit": {"verification": {"verified": verified}},
    }


def found(
    body: str | None = GOOD,
    *,
    title="A title",
    messages=(),
    sender="ThreeMonth03",
    **pull,
):
    commits = pull.pop("commits", [commit()])
    event = {
        "pull_request": {
            "title": title,
            "body": body,
            "user": {"login": "ThreeMonth03"},
            "labels": [],
            **pull,
        },
        "sender": {"login": sender},
    }
    return list(contribution.problems(event, OURS, messages, lambda: commits))


def test_a_complete_description_passes():
    assert not found()
    assert not found(GOOD.replace("\n", "\r\n"))
    assert not found(GOOD.replace("Closes #7\n", ""))


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("## Method\nHow.\n", ""),
        ("How.", ""),
        ("How.", "TODO"),
        ("How.", "- N/A"),
        ("How.", "<!-- How. -->"),
        ("How.", "<!-- How."),
        ("## Method\n", "```\n## Method\n```\n"),
        ("## Results", "## Method\nAgain.\n\n## Results"),
        ("Closes #7\nRelated to #8", "Related to nothing"),
        ("Closes #7\nRelated to #8", "Fixes regression from #8"),
        ("Closes #7\nRelated to #8", "See other/repo#8"),
    ],
)
def test_a_section_must_have_text_and_the_first_one_an_issue(old, new):
    assert GOOD.count(old) == 1
    assert found(GOOD.replace(old, new))


def test_a_description_is_required():
    assert len(found(None)) == 5


@pytest.mark.parametrize(
    "text",
    [
        "This closes #9.",
        "It doesn't fix #9.",
        "Resolved: #9",
        "`Closes #9`",
        f"fixes {OURS}#9",
        f"Closes https://github.com/{OURS}/issues/9",
        "closes other/repo#7",
    ],
)
def test_a_closing_word_needs_its_own_line_under_issue(text):
    for case in (
        found(f"{GOOD}{text}\n"),
        found(GOOD.replace("Related to #8", text)),
        found(title=text),
        found(messages=["Good", text]),
    ):
        assert len(case) == 1
        assert "own line under Issue" in case[0]


def test_a_declared_issue_may_be_named_again():
    assert not found(f"{GOOD}This closes #7.\n", messages=["Fixes #7"])
    assert not found(f"{GOOD}This was closed by #9, see issue #10.\n")


BOT_PULL: dict[str, Any] = {
    "user": {"login": contribution.BOT},
    "labels": [
        {"name": name} for name in ("dependencies", "area:ci", "priority:P2")
    ],
    "sender": contribution.BOT,
}


def test_dependabot_needs_labels_but_no_sections():
    assert not found("Bumps a package.", **BOT_PULL)
    assert len(found("Bumps.", **BOT_PULL | {"labels": []})) == 3


@pytest.mark.parametrize(
    "stranger", [commit("someone"), commit(None), commit(verified=False)]
)
def test_only_dependabot_writes_its_pull_request(stranger):
    assert found("Bumps.", **BOT_PULL, commits=[commit(), stranger])


def test_a_person_who_edits_a_dependabot_pull_request_describes_it():
    assert found("Bumps.", **BOT_PULL | {"sender": "ThreeMonth03"})
    assert not found(GOOD, **BOT_PULL | {"sender": "ThreeMonth03"})


def test_the_program_reads_a_draft_and_an_event(tmp_path, monkeypatch, capsys):
    draft = tmp_path / "draft.md"
    draft.write_text(GOOD)
    assert contribution.main(str(draft)) == 0
    draft.write_text(GOOD + "This closes #9.\n")
    assert contribution.main(str(draft)) == 1
    assert "#9" in capsys.readouterr().out

    def output(*command):
        if command[0] == "git":
            assert command[-1] == "b..h"
            return "Good\0This closes #9."
        assert command[2] == f"repos/{OURS}/compare/b...h?per_page=100"
        return json.dumps([{"commits": [commit("someone")]}])

    monkeypatch.setattr(contribution, "output", output)
    event = {
        "repository": {"full_name": OURS},
        "sender": {"login": contribution.BOT},
        "pull_request": {
            "title": "Bump a package",
            "body": "Bumps.",
            "base": {"sha": "b"},
            "head": {"sha": "h"},
            **BOT_PULL,
        },
    }
    saved = tmp_path / "event.json"
    saved.write_text(json.dumps(event))
    assert contribution.main(str(saved)) == 1
    assert len(capsys.readouterr().out.splitlines()) == 2

"""Exercise squash-merge proof using GitHub API responses."""

import io
import json
import subprocess
from http.client import IncompleteRead
from unittest.mock import Mock
from urllib.parse import quote, urlencode

import pytest

from scripts.ci import verify_main_tree

pytestmark = pytest.mark.unit
MERGE = "a" * 40
HEAD = "b" * 40
TREE = "c" * 40
TESTED = "e" * 40
BASE = "9" * 40
OTHER = "f" * 40
STARTED = "2026-12-20T02:31:00Z"
COMPLETED = "2026-12-20T02:57:40Z"
MERGED = "2026-12-20T02:58:02Z"
LATER = "2026-12-20T03:00:00Z"
QUERY = urlencode({"head_sha": HEAD, "event": "pull_request", "per_page": 100})
PRS = f"commits/{MERGE}/pulls?per_page=100"
BRANCH_PRS = "pulls?head=owner:ci%2Ftopic&state=all&per_page=100"
EVENTS = "issues/1085/events?per_page=100"
RUNS = f"actions/runs?{QUERY}"
PUSHED = f"git/commits/{MERGE}"
HEAD_COMMIT = f"git/commits/{HEAD}"
MERGE_REF = f"git/commits/{TESTED}"
COMPARE = f"compare/{BASE}...{MERGE}?per_page=1"
LOG = f"T ##[group]Run bash scripts/ci/ci.sh\nT   EXPECTED_SHA: {TESTED}\n"
CORE = ("validate", "private-website")
# The jobs that a light push run skips in the other workflows.
OTHER_GATES = {
    43: ("container-images", "Container image security"),
    44: ("dependency-security", "Python lock audit"),
    45: ("observability-offline", "observability-offline"),
}


def jobs_path(run):
    return f"actions/runs/{run}/attempts/1/jobs?per_page=100"


JOBS, OLDER_JOBS = jobs_path(42), jobs_path(41)


def gate_jobs(first_id, names=CORE, **fields):
    return [
        {
            "id": first_id + offset,
            "name": name,
            "head_sha": HEAD,
            "conclusion": "success",
        }
        | fields
        for offset, name in enumerate(names)
    ]


def ready_run(run_id, workflow):
    return {
        "id": run_id,
        "path": f".github/workflows/{workflow}.yml",
        "event": "pull_request",
        "head_sha": HEAD,
        "head_branch": "ci/topic",
        "head_repository": {"id": 7},
        "created_at": STARTED,
        "run_started_at": STARTED,
        "updated_at": COMPLETED,
        "conclusion": "success",
        "pull_requests": [],
        "run_attempt": 1,
    }


@pytest.fixture
def github():
    return {
        PRS: [
            {
                "number": 1085,
                "base": {"ref": "main"},
                "head": {
                    "sha": HEAD,
                    "ref": "ci/topic",
                    "repo": {"id": 7, "owner": {"login": "owner"}},
                },
                "merge_commit_sha": MERGE,
                "merged_at": MERGED,
            }
        ],
        BRANCH_PRS: [{"number": 1085}],
        EVENTS: [{"event": "labeled"}, {"event": "merged"}],
        RUNS: [
            ready_run(42, "ci"),
            *(ready_run(run, name) for run, (name, _) in OTHER_GATES.items()),
        ],
        JOBS: gate_jobs(420),
        **{
            jobs_path(run): gate_jobs(run * 10, (job,))
            for run, (_, job) in OTHER_GATES.items()
        },
        PUSHED: {"tree": {"sha": TREE}, "parents": [{"sha": BASE}]},
        HEAD_COMMIT: {"tree": {"sha": TREE}},
        MERGE_REF: {
            "tree": {"sha": TREE},
            "parents": [{"sha": BASE}, {"sha": HEAD}],
        },
        COMPARE: {"status": "ahead"},
        "logs": {420: LOG},
    }


def verify(github, sleep=None):
    def request(path, *, key=None):
        result = github[path]
        if key is not None:
            assert isinstance(result, list)
        return result

    verify_main_tree.verify_tree(
        request,
        github["logs"].__getitem__,
        MERGE,
        BASE,
        sleep or (lambda _seconds: pytest.fail("unexpected retry")),
    )


@pytest.mark.parametrize(
    ("ref", "login"),
    [
        ("ci/topic", "ThreeMonth03"),
        ("dependabot/uv/dependencies/python-c93ebe8228", "dependabot[bot]"),
        ("revert-1085-ci/topic", "ThreeMonth03"),
    ],
    ids=["never-draft", "dependabot", "revert"],
)
def test_never_draft_prs_use_latest_gates(github, capsys, ref, login):
    # The events fixture has no ready_for_review. It is not required.
    github[PRS][0]["head"]["ref"] = ref
    for run in github[RUNS]:
        run["head_branch"] = ref
    github[
        f"pulls?head=owner:{quote(ref, safe='')}&state=all&per_page=100"
    ] = [{"number": 1085}]
    github[PRS][0]["user"] = {"login": login}
    verify(github)
    assert f"head {HEAD} (validate job 420)" in capsys.readouterr().out


@pytest.mark.parametrize("commit", [PUSHED, HEAD_COMMIT, MERGE_REF])
def test_tree_mismatch_fails(github, commit):
    github[commit]["tree"]["sha"] = OTHER
    with pytest.raises(ValueError, match="main tree differs"):
        verify(github)


def add_pr(github):
    github[PRS].append(github[PRS][0] | {"number": 1086})


def two_records(github):
    github["logs"][420] += f"T   EXPECTED_SHA: {OTHER}\n"


@pytest.mark.parametrize(
    "change",
    [
        lambda g: g[PUSHED].update(parents=[{"sha": OTHER}]),
        lambda g: g[PUSHED]["parents"].append({"sha": HEAD}),
        lambda g: g[PRS][0].update(merge_commit_sha=OTHER),
        lambda g: g[PRS][0].update(base={"ref": "release"}),
        lambda g: g[PRS][0].update(merged_at=None),
        add_pr,
        lambda g: g[RUNS][0].update(path=".github/workflows/copy.yml"),
        lambda g: g[RUNS][0].update(event="push"),
        lambda g: g[RUNS][0].update(head_sha=OTHER),
        lambda g: g[RUNS][0].update(head_branch="other"),
        lambda g: g[RUNS][0].update(head_repository={"id": 8}),
        lambda g: g[BRANCH_PRS].append({"number": 1086}),
        lambda g: g[BRANCH_PRS].clear(),
        lambda g: g[RUNS][0].update(
            pull_requests=[{"number": 999, "base": {"ref": "main"}}]
        ),
        lambda g: g[RUNS][0].update(
            pull_requests=[{"number": 1085, "base": {"ref": "ci/base"}}]
        ),
        lambda g: g[JOBS][0].update(conclusion="failure"),
        lambda g: g[JOBS][1].update(conclusion="failure"),
        lambda g: g[JOBS].pop(),
        lambda g: g[JOBS][0].update(head_sha=OTHER),
        lambda g: g[RUNS][0].update(updated_at=LATER),
        lambda g: g[RUNS][0].update(run_started_at=LATER),
        lambda g: g[RUNS][0].update(conclusion=None),
        lambda g: g[RUNS][0].update(conclusion="cancelled"),
        lambda g: g["logs"].update({420: LOG.replace("EXPECTED", "OTHER")}),
        two_records,
        lambda g: g[MERGE_REF].update(parents=[{"sha": BASE}]),
        lambda g: g[MERGE_REF]["parents"].reverse(),
        lambda g: g[COMPARE].update(status="diverged"),
    ],
)
def test_unverified_evidence_fails(github, change):
    change(github)
    with pytest.raises(ValueError):
        verify(github, sleep=lambda _seconds: None)


@pytest.mark.parametrize("run", OTHER_GATES)
@pytest.mark.parametrize("evidence", ["failed", "skipped", "missing"])
def test_every_skipped_workflow_needs_a_passing_ready_run(
    github, run, evidence
):
    if evidence == "missing":
        github[RUNS] = [row for row in github[RUNS] if row["id"] != run]
    else:
        github[jobs_path(run)][0]["conclusion"] = evidence
    with pytest.raises(ValueError, match=f"{OTHER_GATES[run][0]}.yml run"):
        verify(github)


@pytest.mark.parametrize("gates", ["skipped", "renamed", "missing"])
def test_newest_run_without_gates_hides_an_older_pass(github, gates):
    # A successful run does not prove that its gates executed.
    github[RUNS].append(ready_run(46, "ci") | {"run_started_at": COMPLETED})
    jobs = gate_jobs(460, conclusion="skipped")
    if gates == "renamed":
        for job in jobs:
            job["name"] += " (draft)"
    github[jobs_path(46)] = [] if gates == "missing" else jobs
    with pytest.raises(ValueError, match="newest ci.yml run did not pass its"):
        verify(github)


def test_rebased_head_uses_its_own_hosted_run(github):
    # The merge helper pushed HEAD after rebasing the approved commit.
    approved = [
        row | {"id": row["id"] + 100, "head_sha": OTHER}
        for row in github[RUNS]
    ]
    rebased = github[RUNS]
    github[RUNS] = approved + rebased
    verify(github)
    github[RUNS] = approved
    with pytest.raises(ValueError, match="no ci.yml run"):
        verify(github)


@pytest.mark.parametrize("latest", ["success", "failure", None])
def test_only_the_newest_run_decides(github, latest):
    earlier = "failure" if latest == "success" else "success"
    github[RUNS].append(ready_run(41, "ci") | {"conclusion": earlier})
    github[RUNS][0].update(
        run_started_at="2026-12-20T02:40:00Z", conclusion=latest
    )
    github[OLDER_JOBS] = gate_jobs(410, conclusion=earlier)
    github["logs"][410] = LOG
    if latest == "success":
        verify(github)
    else:
        with pytest.raises(ValueError, match="newest ci.yml run did not pass"):
            verify(github)


def test_failed_rerun_hides_a_later_created_pass(github):
    # Run 41 failed again after run 42 passed, but keeps its creation date.
    github[RUNS].append(
        ready_run(41, "ci")
        | {
            "created_at": "2026-12-20T02:00:00Z",
            "run_started_at": "2026-12-20T02:40:00Z",
            "run_attempt": 2,
            "conclusion": "failure",
        }
    )
    with pytest.raises(ValueError, match="newest ci.yml run did not pass"):
        verify(github)


@pytest.mark.parametrize(
    "event", ["base_ref_changed", "automatic_base_change_succeeded"]
)
def test_changed_base_branch_fails(github, event):
    github[EVENTS].append({"event": event})
    with pytest.raises(ValueError, match="PR #1085 changed its base branch"):
        verify(github)


def test_latest_attempt_replaces_an_earlier_failure(github):
    github[RUNS][0]["run_attempt"] = 2
    github["actions/runs/42/attempts/2/jobs?per_page=100"] = github[JOBS]
    github[JOBS] = gate_jobs(430, conclusion="failure")
    verify(github)


def test_pr_lookup_retries_then_fails_closed(github):
    found, sleeps = github[PRS], []
    github[PRS] = []
    with pytest.raises(ValueError, match="expected one merged main PR"):
        verify(github, sleep=sleeps.append)
    assert sleeps == [10, 10]
    responses = iter([[], found])

    def lagging(seconds):
        sleeps.append(seconds)
        github[PRS] = next(responses)

    sleeps.clear()
    verify(github, sleep=lagging)
    assert sleeps == [10, 10]


def test_invalid_merged_head_fails(github):
    github[PRS][0]["head"]["sha"] = "not-a-commit"
    with pytest.raises(ValueError, match="invalid merged PR head commit"):
        verify(github)


@pytest.mark.parametrize(
    ("key", "pages", "expected"),
    [
        (None, {"status": "ahead"}, {"status": "ahead"}),
        ("", [[{"n": 1}], [{"n": 2}]], [{"n": 1}, {"n": 2}]),
        (
            "jobs",
            [{"jobs": [{"n": 1}]}, {"jobs": [{"n": 2}]}],
            [{"n": 1}, {"n": 2}],
        ),
    ],
    ids=["object", "list-pages", "keyed-pages"],
)
def test_api_flattens_paginated_pages(monkeypatch, key, pages, expected):
    calls = []

    def check_output(args, timeout):
        calls.append((args, timeout))
        return json.dumps(pages).encode()

    monkeypatch.setattr(
        verify_main_tree.subprocess, "check_output", check_output
    )
    assert verify_main_tree.api("o/r", "path", key=key) == expected
    paging = [] if key is None else ["--paginate", "--slurp"]
    assert calls == [(["gh", "api", "repos/o/r/path", *paging], 30)]


def test_job_log_keeps_token_off_redirects(monkeypatch):
    seen = []

    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

    def urlopen(request, timeout):
        seen.append((request, timeout))
        return Response(b"log \xff")

    monkeypatch.setenv("GITHUB_API_URL", "https://api.example.test")
    monkeypatch.setenv("GH_TOKEN", "secret")
    monkeypatch.setattr(verify_main_tree, "urlopen", urlopen)
    assert verify_main_tree.job_log("o/r", 5) == "log \ufffd"
    ((request, timeout),) = seen
    assert timeout == 30
    assert (
        request.full_url
        == "https://api.example.test/repos/o/r/actions/jobs/5/logs"
    )
    assert request.unredirected_hdrs == {"Authorization": "Bearer secret"}
    assert not request.headers


@pytest.mark.parametrize(
    ("missing", "error", "mode"),
    [
        (None, None, "light"),
        (None, ValueError("tree differs"), "full"),
        (None, OSError("log unavailable"), "full"),
        (None, IncompleteRead(b"partial log"), "full"),
        (None, subprocess.TimeoutExpired("gh", 30), "full"),
        ("GITHUB_SHA", None, "full"),
        ("CI_BASE_SHA", None, "full"),
    ],
)
def test_main_selects_light_only_after_verification(
    monkeypatch, tmp_path, capsys, missing, error, mode
):
    output = tmp_path / "github-output"
    environment = {
        "GITHUB_REPOSITORY": "o/r",
        "GITHUB_SHA": MERGE,
        "CI_BASE_SHA": BASE,
        "GITHUB_OUTPUT": str(output),
    }
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    if missing:
        monkeypatch.delenv(missing)
    verify_tree = Mock(side_effect=error)
    monkeypatch.setattr(verify_main_tree, "verify_tree", verify_tree)
    verify_main_tree.main()
    assert output.read_text(encoding="utf-8") == f"mode={mode}\n"
    assert ("not verified" in capsys.readouterr().err) == (mode == "full")
    if not missing:
        ((request, read_log, commit, base), _) = verify_tree.call_args
        assert (request.args, read_log.args) == (("o/r",), ("o/r",))
        assert (commit, base) == (MERGE, BASE)

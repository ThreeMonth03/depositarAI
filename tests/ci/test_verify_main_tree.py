"""Exercise squash-merge proof using GitHub API responses."""

import io
import json
import os
import subprocess
from pathlib import Path
from urllib.parse import urlencode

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
RUNS = f"actions/workflows/ci.yml/runs?{QUERY}"
JOBS = "actions/runs/42/attempts/1/jobs?per_page=100"
OLDER_JOBS = "actions/runs/41/attempts/1/jobs?per_page=100"
MERGE_REF = f"git/commits/{TESTED}"
COMPARE = f"compare/{BASE}...{MERGE}?per_page=1"
LOG = f"T ##[group]Run bash scripts/ci/ci.sh\nT   EXPECTED_SHA: {TESTED}\n"


def gate_jobs(first_id, **fields):
    names = ("validate", "private-website")
    return [
        {
            "id": first_id + offset,
            "name": name,
            "head_sha": HEAD,
            "status": "completed",
            "conclusion": "success",
            "completed_at": COMPLETED,
        }
        | fields
        for offset, name in enumerate(names)
    ]


@pytest.fixture
def github():
    return {
        PRS: [
            {
                "number": 1085,
                "base": {"ref": "main"},
                "head": {"sha": HEAD, "ref": "ci/topic", "repo": {"id": 7}},
                "merge_commit_sha": MERGE,
                "merged_at": MERGED,
            }
        ],
        RUNS: [
            {
                "id": 42,
                "event": "pull_request",
                "head_sha": HEAD,
                "head_branch": "ci/topic",
                "head_repository": {"id": 7},
                "created_at": STARTED,
                "pull_requests": [],
                "run_attempt": 1,
            }
        ],
        JOBS: gate_jobs(420),
        MERGE_REF: {
            "tree": {"sha": TREE},
            "parents": [{"sha": BASE}, {"sha": HEAD}],
        },
        # A head-tree comparison would accept the tested-tree mismatch.
        f"git/commits/{HEAD}": {"tree": {"sha": TREE}},
        COMPARE: {"status": "ahead"},
        "logs": {420: LOG},
    }


def verify(github, tree=TREE, sleep=None):
    def request(path, *, key=None):
        result = github[path]
        if key is not None:
            assert isinstance(result, list)
        return result

    verify_main_tree.verify_tree(
        request,
        github["logs"].__getitem__,
        MERGE,
        tree,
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
    # No timeline fixture: a ready_for_review event is not required.
    github[PRS][0]["head"]["ref"] = github[RUNS][0]["head_branch"] = ref
    github[PRS][0]["user"] = {"login": login}
    verify(github)
    assert f"head {HEAD} (validate job 420)" in capsys.readouterr().out


@pytest.mark.parametrize("target", ["main", "tested"])
def test_tree_mismatch_fails(github, target):
    tree = TREE
    if target == "main":
        tree = OTHER
    else:
        github[MERGE_REF]["tree"]["sha"] = OTHER
    with pytest.raises(ValueError, match="tree CI tested"):
        verify(github, tree)


def add_pr(github):
    github[PRS].append(github[PRS][0] | {"number": 1086})


def two_records(github):
    github["logs"][420] += f"T   EXPECTED_SHA: {OTHER}\n"


@pytest.mark.parametrize(
    "change",
    [
        lambda g: g[PRS][0].update(merge_commit_sha=OTHER),
        lambda g: g[PRS][0].update(base={"ref": "release"}),
        lambda g: g[PRS][0].update(merged_at=None),
        add_pr,
        lambda g: g[RUNS][0].update(event="push"),
        lambda g: g[RUNS][0].update(head_sha=OTHER),
        lambda g: g[RUNS][0].update(head_branch="other"),
        lambda g: g[RUNS][0].update(head_repository={"id": 8}),
        lambda g: g[RUNS][0].update(created_at=LATER),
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
        lambda g: g[JOBS][1].update(completed_at=LATER),
        lambda g: g[JOBS][0].update(status="in_progress", completed_at=None),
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


@pytest.mark.parametrize("latest", ["success", "failure"])
def test_latest_completed_run_decides(github, latest):
    earlier = "failure" if latest == "success" else "success"
    github[RUNS].append(github[RUNS][0] | {"id": 41, "created_at": STARTED})
    github[RUNS][0]["created_at"] = "2026-12-20T02:40:00Z"
    github[OLDER_JOBS] = gate_jobs(410, conclusion=earlier)
    github["logs"][410] = LOG
    github[JOBS][0]["conclusion"] = latest
    if latest == "success":
        verify(github)
    else:
        with pytest.raises(ValueError, match="latest ready CI gates failed"):
            verify(github)


def test_later_rerun_preserves_premerge_evidence(github):
    github[RUNS][0]["run_attempt"] = 2
    rerun = gate_jobs(430, conclusion="failure", completed_at=LATER)
    github["actions/runs/42/attempts/2/jobs?per_page=100"] = rerun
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


@pytest.fixture
def push_checkout(monkeypatch, tmp_path):
    def git(*args):
        return subprocess.check_output(
            ["git", *args], cwd=tmp_path, text=True, timeout=10
        ).strip()

    for name in tuple(os.environ):
        if name.startswith("GIT_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    git("init", "--quiet", "--template=")
    git("config", "user.name", "CI fixture")
    git("config", "user.email", "ci@example.test")
    git("commit", "-qm", "Fixture push", "--allow-empty")
    commit, tree = git("rev-parse", "HEAD", "HEAD^{tree}").splitlines()
    output = tmp_path / "github-output"

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_SHA", commit)
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    for name in ("CI_BASE_SHA", "CI_DIVERGENCE_SET", "CI_VERIFY_MAIN_TREE"):
        monkeypatch.delenv(name, raising=False)
    return commit, tree, output


def commit_chain_file(path, content):
    git = verify_main_tree.chain_git
    file = Path(path)
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(content, encoding="utf-8")
    git("add", "--", path)
    git("commit", "-qm", "Fixture change")
    return git("rev-parse", "HEAD")


@pytest.fixture
def chain_history(push_checkout):
    git = verify_main_tree.chain_git
    old_base = commit_chain_file("src/app.py", "value = 1\n")
    approved = commit_chain_file("src/app.py", "value = 2\n")
    old_tree = git("rev-parse", "HEAD^{tree}")
    git("checkout", "--detach", old_base)
    return push_checkout[0], old_base, approved, old_tree


def stub_verify_tree(monkeypatch, verify_tree=None):
    calls = []
    monkeypatch.setattr(
        verify_main_tree,
        "verify_tree",
        verify_tree or (lambda *args: calls.append(args)),
    )
    return calls


def test_main_verifies_checked_out_push_commit(monkeypatch, push_checkout):
    expected_commit, expected_tree, output = push_checkout
    calls = stub_verify_tree(monkeypatch)
    assert verify_main_tree.main() == 0
    ((request, read_log, commit, tree),) = calls
    assert (request.args, read_log.args, commit, tree) == (
        ("o/r",),
        ("o/r",),
        expected_commit,
        expected_tree,
    )
    assert output.read_text(encoding="utf-8") == "mode=full\n"


def fail_tree(*_args):
    raise ValueError("tree differs")


@pytest.mark.parametrize(
    ("matches_checkout", "verify_tree", "message"),
    [
        (False, None, "checkout differs from the push commit"),
        (True, fail_tree, "tree differs"),
    ],
    ids=["checkout", "verification"],
)
@pytest.mark.usefixtures("push_checkout")
def test_main_reports_failures(
    monkeypatch, capsys, matches_checkout, verify_tree, message
):
    if not matches_checkout:
        monkeypatch.setenv("GITHUB_SHA", OTHER)
    stub_verify_tree(monkeypatch, verify_tree)
    assert verify_main_tree.main() == 1
    assert capsys.readouterr().err.splitlines()[-1] == (
        f"Main tree verification failed: {message}"
    )


@pytest.mark.usefixtures("push_checkout")
def test_main_requires_push_environment(monkeypatch, capsys):
    monkeypatch.delenv("GITHUB_SHA", raising=False)
    assert verify_main_tree.main() == 1
    assert (
        capsys.readouterr().err
        == "Main tree verification failed: 'GITHUB_SHA'\n"
    )


def test_git_revision_resolves_one_revision(monkeypatch):
    calls = []

    def check_output(args, *, text, timeout):
        calls.append((args, text, timeout))
        return f"{TREE}\n"

    monkeypatch.setattr(
        verify_main_tree.subprocess, "check_output", check_output
    )
    assert verify_main_tree.git_revision("HEAD^{tree}") == TREE
    assert calls == [
        (["git", "rev-parse", "--verify", "HEAD^{tree}"], True, 10)
    ]


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("matched", "light"),
        ("github-ui", "full"),
        ("gh-pr-merge", "full"),
        ("revert-button", "full"),
        ("missing-status", "full"),
        ("failed-status", "full"),
        ("pending-status", "full"),
        ("late-status", "full"),
        ("wrong-base", "full"),
        ("invalid-base", "full"),
        ("wrong-head", "full"),
        ("invalid-head", "full"),
        ("unidentified-merge", "full"),
        ("unknown-variable", "full"),
        ("misspelled-variable-no-parity", "full"),
        ("set-true", "full"),
        ("set-false", "full"),
        ("set-empty", "full"),
        ("set-space", "full"),
        ("set-zero", "full"),
    ],
)
def test_main_mode_requires_positive_evidence(github, case, expected):
    proof = "1" * 32
    trailer = f"{verify_main_tree.PARITY_TRAILER}: {proof}"
    statuses = f"commits/{HEAD}/statuses?per_page=100"
    success = {
        "context": verify_main_tree.PARITY_CONTEXT,
        "state": "success",
        "description": verify_main_tree.parity_description(1085, BASE, proof),
        "created_at": COMPLETED,
    }
    github[statuses] = [success]
    variable_name = "CI_RECEIPT_DIVERGENCE"
    variables = {}
    base = BASE
    if case in {"github-ui", "gh-pr-merge", "revert-button"}:
        trailer = "Ordinary squash without the helper trailer."
    elif case == "misspelled-variable-no-parity":
        variables["CI_RECEIPT_DIVERGANCE"] = "true"
        github[statuses] = []
    elif case == "missing-status":
        github[statuses] = [success | {"context": "other"}]
    elif case in {"failed-status", "pending-status"}:
        github[statuses].insert(
            0,
            success
            | {"state": case.split("-")[0].replace("failed", "failure")},
        )
    elif case == "late-status":
        success["created_at"] = LATER
    elif case in {"wrong-base", "invalid-base"}:
        base = OTHER if case == "wrong-base" else "invalid"
    elif case in {"wrong-head", "invalid-head"}:
        github[PRS][0]["head"]["sha"] = (
            OTHER if case == "wrong-head" else "invalid"
        )
    elif case == "unidentified-merge":
        github[PRS] = []
    elif case.startswith("set-"):
        value = case.removeprefix("set-")
        variables[variable_name] = {
            "empty": "",
            "space": " ",
            "zero": "0",
        }.get(value, value)

    present = str(variable_name in variables).lower()
    assert (
        verify_main_tree.main_mode(
            lambda path, **_kwargs: github[path],
            MERGE,
            base,
            trailer,
            None if case == "unknown-variable" else present,
            sleep=lambda _seconds: None,
        )
        == expected
    )


@pytest.mark.parametrize(
    ("case", "reason"),
    [
        ("shallow", None),
        ("full-checkout", None),
        ("patch", "chain PR patch differs"),
        ("overlap", "chain base touched a PR file"),
        ("scripts/ci/example.py", "chain base touched a CI input"),
        ("dependencies/uv.lock", "chain base touched a CI input"),
        ("deploy/docker/ci/Dockerfile", "chain base touched a CI input"),
        ("old-tree", "chain receipt tree differs"),
        ("new-tree", "chain merged tree or base differs"),
        ("old-base", "chain old base differs"),
        ("new-base", "chain new base differs from the squash parent"),
        ("unbound", "no matching pre-merge parity status"),
    ],
)
def test_main_mode_checks_rebase_chain(
    chain_history, github, tmp_path, monkeypatch, capsys, case, reason
):
    git = verify_main_tree.chain_git
    initial, old_base, approved, old_tree = chain_history
    if case == "overlap":
        commit_chain_file("src/app.py", "value = 0\n")
        commit_chain_file("src/app.py", "value = 1\n")
    base = commit_chain_file(
        case if "/" in case else "src/base.txt", "base change\n"
    )
    merge = commit_chain_file(
        "src/app.py", "value =  2\n" if case == "patch" else "value = 2\n"
    )
    tree = git("rev-parse", "HEAD^{tree}")
    proof = f"{'1' * 32} {approved} {old_tree} {tree} {old_base} {base}"
    trailer = proof
    if case in {"old-tree", "unbound"}:
        trailer = proof.replace(old_tree, tree)
    if case == "new-tree":
        trailer = proof.replace(tree, old_tree)
    if case == "old-base":
        trailer = proof.replace(old_base, initial)
    if case == "new-base":
        base = old_base
        trailer = f"{proof.rsplit(' ', 1)[0]} {base}"

    pr = github[PRS][0] | {"merge_commit_sha": merge}
    github[f"commits/{merge}/pulls?per_page=100"] = [pr]
    github[f"commits/{HEAD}/statuses?per_page=100"] = [
        {
            "context": verify_main_tree.PARITY_CONTEXT,
            "state": "success",
            "created_at": COMPLETED,
            "description": verify_main_tree.parity_description(
                pr["number"], base, proof if case == "unbound" else trailer
            ),
        }
    ]
    if case in {"shallow", "full-checkout"}:
        clone = tmp_path / "clone"
        if case == "shallow":
            git("clone", "-q", "--depth=1", tmp_path.as_uri(), str(clone))
        else:
            bundle = str(tmp_path / "push.bundle")
            git("branch", "pushed", merge)
            git("bundle", "create", bundle, "pushed")
            git("clone", "-q", "--branch", "pushed", bundle, str(clone))
        monkeypatch.chdir(clone)
        git("remote", "set-url", "origin", tmp_path.as_uri())
        with pytest.raises(subprocess.CalledProcessError):
            git("cat-file", "-e", approved)

    mode = verify_main_tree.main_mode(
        lambda path, **_kwargs: github[path],
        merge,
        base,
        f"{verify_main_tree.PARITY_TRAILER}: {trailer}",
        "false",
    )
    lines = capsys.readouterr().err.splitlines()
    assert mode == ("full" if reason else "light")
    if reason:
        (line,) = lines
        assert reason in line
    else:
        assert lines == []


@pytest.mark.parametrize(
    ("path", "rule"),
    [
        ("Makefile", "repository root file"),
        ("ruff.toml", "repository root file"),
        ("conftest.py", "repository root file"),
        (".github/workflows/ci.yml", "top-level dot path"),
        (".pre-commit-config.yaml", "top-level dot path"),
        (".basedpyright/baseline.json", "top-level dot path"),
        (".hadolint.yaml", "top-level dot path"),
        (".yamllint.yml", "top-level dot path"),
        ("tests/feature/conftest.py", "pytest configuration"),
        ("web/eslint.config.js", "tool configuration"),
        ("web/line\nbreak.config.js", "tool configuration"),
        ("web/tsconfig.json", "TypeScript configuration"),
        ("web/tsconfig.build.json", "TypeScript configuration"),
        ("web/package.json", "package manifest"),
        ("web/package-lock.json", "lock file"),
        ("vendor/tool.lock", "lock file"),
        ("vendor/pnpm-lock.yaml", "lock file"),
        ("vendor/go.sum", "lock file"),
        ("dependencies/pyproject.toml", "dependencies"),
        ("scripts/ci/jobs.toml", "lane manifest or runner"),
        ("deploy/docker/ci/Dockerfile.dockerignore", "CI image recipe"),
    ],
)
def test_check_chain_rejects_base_configuration(chain_history, path, rule):
    git = verify_main_tree.chain_git
    _, old_base, approved, old_tree = chain_history
    base = commit_chain_file(path, "base configuration\n")
    commit_chain_file("src/app.py", "value = 2\n")
    tree = git("rev-parse", "HEAD^{tree}")
    with pytest.raises(ValueError) as error:
        verify_main_tree.check_chain(
            git, approved, old_tree, tree, old_base, base
        )
    assert str(error.value) == (
        f"chain base touched a CI input ({rule}): {os.fsencode(path)!r}"
    )


def test_check_chain_rejects_ci_input_introduced_by_merge(chain_history):
    git = verify_main_tree.chain_git
    _, old_base, approved, old_tree = chain_history
    side = commit_chain_file("src/side.txt", "side change\n")
    git("checkout", "--detach", old_base)
    git("merge", "--no-ff", "--no-commit", side)
    base = commit_chain_file("scripts/ci/merge_only.py", "merge change\n")
    commit_chain_file("src/app.py", "value = 2\n")
    tree = git("rev-parse", "HEAD^{tree}")
    with pytest.raises(ValueError, match="chain base touched a CI input"):
        verify_main_tree.check_chain(
            git, approved, old_tree, tree, old_base, base
        )


def test_check_chain_refuses_unchanged_base(chain_history):
    git = verify_main_tree.chain_git
    _, old_base, approved, old_tree = chain_history
    with pytest.raises(ValueError, match="chain old base differs"):
        verify_main_tree.check_chain(
            git, approved, old_tree, old_tree, old_base, old_base
        )


def test_check_chain_refuses_empty_patch(push_checkout):
    git = verify_main_tree.chain_git
    old_base, old_tree, _ = push_checkout
    base = commit_chain_file("src/base.txt", "base change\n")
    tree = git("rev-parse", "HEAD^{tree}")
    with pytest.raises(ValueError, match="chain PR patch differs"):
        verify_main_tree.check_chain(
            git, old_base, old_tree, tree, old_base, base
        )


def test_main_mode_only_emits_even_without_tree_proof(
    monkeypatch, push_checkout
):
    _, _, output = push_checkout
    calls = stub_verify_tree(monkeypatch)
    monkeypatch.setenv("CI_VERIFY_MAIN_TREE", "false")
    assert verify_main_tree.main() == 0
    assert output.read_text(encoding="utf-8") == "mode=full\n"
    assert calls == []

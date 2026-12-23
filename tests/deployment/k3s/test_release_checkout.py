"""Make the checkout of a release with real Git and a local repository."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from depositarai.operations.shared.paths import repository_root

SCRIPT = repository_root() / "scripts/operations/k3s-release-checkout.sh"
INTERRUPTED_GIT = Path(__file__).with_name("fixtures") / "interrupted_git.sh"
# These stand-ins only say that something from the commit ran.
TOOLS = 'echo "tools in $1"\n'
RELEASE = 'echo "release in ${PWD##*/}: $*"\n'


@pytest.fixture
def repository(tmp_path):
    root = tmp_path / "repository"

    def git(*arguments):
        identity = ("-c", "user.name=a", "-c", "user.email=a@example.test")
        command = ("git", *identity, "-C", root, *arguments)
        result = subprocess.run(command, check=True, stdout=subprocess.PIPE)
        return result.stdout.decode().strip()

    scripts = root / "scripts/operations"
    scripts.mkdir(parents=True)
    (scripts / "k3s-release-tools.sh").write_text(TOOLS)
    (scripts / "k3s-release.sh").write_text(RELEASE)
    git("init", "--quiet", "--initial-branch=main")
    git("add", ".")
    git("commit", "--quiet", "--message=first")
    return git, root


@pytest.fixture
def start(tmp_path, repository):
    state = tmp_path / "state"
    state.mkdir()

    def start(commit, **changes):
        # The unit gets the text of the script, not its file.
        command = ("bash", "-c", SCRIPT.read_text(), "bash", commit)
        return subprocess.run(
            (*command, repository[1], "--pull-only", "site"),
            env={**os.environ, "STATE_DIRECTORY": state, **changes},
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )

    return start, state


def test_a_release_runs_in_a_checkout_of_its_commit(repository, start):
    git, _ = repository
    run, state = start
    first = git("rev-parse", "HEAD")
    git("commit", "--quiet", "--allow-empty", "--message=second")
    second = git("rev-parse", "HEAD")
    for commit in (first, second, first):
        result = run(commit)
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines() == [
            f"tools in {state}",
            f"release in {commit}: --pull-only site",
        ]
        head = (state / commit / ".git/HEAD").read_text()
        assert head == f"{commit}\n"
    assert {path.name for path in state.iterdir()} == {first, second}


@pytest.mark.parametrize("known", [True, False])
def test_nothing_runs_from_a_commit_outside_main(repository, start, known):
    git, _ = repository
    run, state = start
    git("switch", "--quiet", "--create", "another")
    git("commit", "--quiet", "--allow-empty", "--message=another")
    commit = git("rev-parse", "HEAD")
    if known:  # Main was rewritten after the first release of this commit.
        git("branch", "--force", "main", commit)
        assert run(commit).returncode == 0
        git("branch", "--force", "main", "another~1")
    result = run(commit)
    assert result.returncode == 1
    assert "Check out a commit of origin/main first." in result.stderr
    assert result.stdout == ""


@pytest.mark.parametrize("known", [True, False])
def test_a_tag_never_stands_for_the_branch(repository, start, known):
    git, root = repository
    run, state = start
    git("switch", "--quiet", "--create", "another")
    git("commit", "--quiet", "--allow-empty", "--message=another")
    commit = git("rev-parse", "HEAD")
    for name in ("main", "origin/main", "refs/remotes/origin/main"):
        git("tag", name, commit)
    if known:
        checkout = state / commit
        clone = ("git", "clone", "--quiet", "--branch=another", root, checkout)
        subprocess.run(clone, check=True)
        assert (checkout / ".git/refs/tags/origin/main").exists() or (
            "refs/tags/origin/main"
            in (checkout / ".git/packed-refs").read_text()
        )
    result = run(commit)
    assert result.returncode == 1
    assert "Check out a commit of origin/main first." in result.stderr
    assert result.stdout == ""
    # A commit of the branch still works, and no tag comes along.
    commit = git("rev-parse", "refs/heads/main")
    assert run(commit).returncode == 0
    tags = ("git", "-C", state / commit, "tag")
    assert subprocess.run(tags, check=True, stdout=-1).stdout == b""


@pytest.mark.parametrize("step", ["clone", "checkout"])
def test_an_interrupted_download_doesn_t_block_the_next_start(
    repository, start, tmp_path, step
):
    git, _ = repository
    run, state = start
    commit = git("rev-parse", "HEAD")
    programs = tmp_path / "programs"
    programs.mkdir()
    (programs / "git").symlink_to(INTERRUPTED_GIT)
    result = run(
        commit,
        PATH=f"{programs}:{os.environ['PATH']}",
        REAL_GIT=shutil.which("git"),
        STOP_AFTER=step,
    )
    assert result.returncode == -9
    assert not (state / commit).exists()
    result = run(commit)
    assert result.returncode == 0, result.stderr
    assert {path.name for path in state.iterdir()} == {commit}

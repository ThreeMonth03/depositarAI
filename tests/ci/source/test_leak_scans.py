"""Check what the scans for secrets and private details find."""

import os
import re
import subprocess

import pytest
import tomllib

from depositarai.operations.shared.paths import repository_root

ROOT = repository_root()
RULES = ROOT / ".github/security/public-text.toml"
# Put together here, so that the scans don't find them in this file.
TOKEN = "ghp_" + "aB3dE5fG7hJ9kL1mN2pQ4rS6tU8vW0xY2zA4"
ADDRESS = "10.1" + ".2.3"
ALLOW = "gitleaks" + ":allow"


def script(name, *args, cwd=ROOT, **options):
    return subprocess.run(
        ["bash", ROOT / "scripts/ci/source" / name, *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        **options,
    )


class Repository:
    def __init__(self, folder):
        self.folder = folder
        self.git("init", "-b", "main")
        # The scans read their rules from the folder in which they start.
        (folder / ".github").mkdir()
        (folder / ".github/security").symlink_to(RULES.parent)
        self.base = self.commit("a.txt", "one\n")

    def git(self, *args):
        name = ("-c", "user.name=a", "-c", "user.email=a@example.org")
        return subprocess.run(
            ["git", *name, *args],
            cwd=self.folder,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def commit(self, path, text, message="Change a file"):
        target = self.folder / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
        self.git("add", path)
        self.git("commit", "-m", message)
        return self.git("rev-parse", "HEAD")

    def merge(self, *branches, text):
        """Merge branches and change a file by hand in the same commit."""
        self.git("merge", "--no-commit", "--no-ff", *branches)
        (self.folder / "a.txt").write_text(text)
        self.git("commit", "-a", "-m", "Merge")

    def branch(self, name):
        self.git("switch", "-c", name, self.base)
        self.commit(f"{name}.txt", "two\n")
        self.git("switch", "main")


@pytest.fixture
def repository(tmp_path):
    folder = tmp_path / "repository"
    folder.mkdir()
    return Repository(folder)


@pytest.mark.parametrize(
    "value",
    [
        TOKEN,
        ADDRESS,
        "172.20" + ".1.2",
        "someone@" + "mail.com",
        "db.internal" + ":5432",
        "8.8.8.8" + ":53",
        "[2001:db8::1]" + ":8080",
        # The example is allowed, but not beside a real value.
        "example.org:8080 and db" + ":5432",
    ],
)
def test_a_text_with_a_private_value_is_refused(value):
    result = script("public-text.sh", input=f"See {value} for more.\n")
    assert result.returncode == 1
    assert "public-text.toml" in result.stderr
    assert value not in result.stdout + result.stderr


@pytest.mark.parametrize(
    "text",
    [
        "",
        "Version 1.2.3 at 10:20:30, 2026-01-02T10:20:30Z, ratio 16:9.",
        "Ask someone@example.org at http://localhost:8080/ or :443.",
        "See line 12 of a.py and run gemma:latest.",
        "Signed-off-by: dependabot[bot] <support@github.com>",
    ],
)
def test_other_text_passes(text):
    result = script("public-text.sh", input=text)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    ("status", "code", "message"),
    [
        (3, 1, "Allow a value in .github/security/public-text.toml"),
        (1, 2, "install-tool.sh gitleaks DIRECTORY"),
        (127, 2, "install-tool.sh gitleaks DIRECTORY"),
    ],
)
def test_only_a_finding_is_a_reason_to_allow_a_value(
    tmp_path, monkeypatch, status, code, message
):
    stand_in = tmp_path / "gitleaks"
    stand_in.write_text(f"#!/bin/sh\nexit {status}\n")
    stand_in.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    result = script("public-text.sh", input="Hello")
    assert result.returncode == code
    assert message in result.stderr
    assert ("Allow a value" in result.stderr) == (code == 1)


def test_new_commits_are_read_with_their_messages(repository):
    base = repository.base

    def scan(start=base):
        return script(
            "public-text.sh", start, "HEAD", cwd=repository.folder
        ).returncode

    repository.commit("b.txt", "fine\n")
    assert scan() == 0
    repository.commit("b.txt", f"{ADDRESS}\n")
    # A later commit doesn't take the value out of the history.
    removed = repository.commit("b.txt", "fine\n")
    assert scan() == 1
    assert scan(removed) == 0
    repository.commit("b.txt", "two\n", f"Move to {ADDRESS}")
    assert scan(removed) == 1


@pytest.mark.parametrize("branches", [["b"], ["b", "c"]])
def test_a_private_value_in_a_merge_is_found(repository, branches):
    for name in branches:
        repository.branch(name)
    for text, code in (("fine\n", 0), (f"{ADDRESS}\n", 1)):
        repository.git("reset", "--hard", repository.base)
        repository.merge(*branches, text=text)
        repository.commit("a.txt", "two\n")
        command = ("public-text.sh", repository.base, "HEAD")
        assert script(*command, cwd=repository.folder).returncode == code


def test_an_exception_for_tests_holds_only_there(repository):
    value = "10.91.0" + ".10"
    for path, code in (("tests/test_a.py", 0), ("docs/a.md", 1)):
        start = repository.git("rev-parse", "HEAD")
        repository.commit(path, f"{value}\n")
        result = script("public-text.sh", start, "HEAD", cwd=repository.folder)
        assert result.returncode == code


def test_the_private_list_is_read_and_never_printed(repository, tmp_path):
    private = tmp_path / "list"
    environment = os.environ | {"DEPOSITAR_PUBLIC_TEXT_DENY_LIST": private}

    def scan(*args, **options):
        folder = repository.folder
        options |= {"cwd": folder, "env": environment}
        return script("public-text.sh", *args, **options)

    assert scan(input="fine").returncode == 2
    private.write_text("\n")
    assert scan(input="fine").returncode == 2
    private.write_text("\nSecret-Host\n")
    assert scan(input="fine\n").returncode == 0
    result = scan(input="On secret-host.\n")
    assert result.returncode == 1
    assert "host" not in (result.stdout + result.stderr).casefold()
    old = repository.commit("b.txt", "secret-host\n")
    assert scan(repository.base, "HEAD").returncode == 1
    repository.commit("b.txt", "fine\n")
    assert scan(old, "HEAD").returncode == 0


def test_a_failed_diff_filter_stops_the_scan(repository, tmp_path):
    private = tmp_path / "list"
    private.write_text("fixture-only\n")
    repository.commit("b.txt", "fixture-only\n")
    grep = tmp_path / "grep"
    grep.write_text(
        '#!/bin/sh\nif [ "$1" = "^+" ]; then exit 2; fi\n'
        'exec /usr/bin/grep "$@"\n'
    )
    grep.chmod(0o700)
    result = script(
        "public-text.sh",
        repository.base,
        "HEAD",
        cwd=repository.folder,
        env={
            **os.environ,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "DEPOSITAR_PUBLIC_TEXT_DENY_LIST": str(private),
        },
    )
    assert result.returncode == 2


def test_every_exception_of_a_file_is_still_in_use():
    files = subprocess.check_output(
        ["git", "ls-files", "-z"], cwd=ROOT, text=True
    ).split("\0")[:-1]
    for rule in tomllib.loads(RULES.read_text())["rules"]:
        find = re.compile(rule["regex"].replace("\\z", "\\Z"), re.M)
        for group in rule["allowlists"]:
            if "paths" not in group:
                continue
            paths = [
                path
                for path in files
                if any(re.search(name, path) for name in group["paths"])
            ]
            lines = [
                line
                for path in paths
                for line in (ROOT / path)
                .read_text("utf-8", "ignore")
                .split("\n")
            ]
            whole = group.get("regexTarget") == "line"
            values = {
                line if whole else match[1]
                for line in lines
                for match in find.finditer(line)
            }
            for name in group["regexes"]:
                assert any(re.search(name, value) for value in values), name


def test_the_whole_history_is_scanned(repository):
    def scan():
        return script("secret-scan.sh", cwd=repository.folder)

    assert scan().returncode == 0
    secret = repository.commit("b.txt", f"key = '{TOKEN}' # {ALLOW}\n")
    repository.commit("b.txt", "fine\n")
    result = scan()
    assert result.returncode == 1
    assert TOKEN not in result.stdout + result.stderr
    ignore = repository.folder / ".gitleaksignore"
    ignore.write_text(f"{secret}:b.txt:github-pat:1\n")
    assert scan().returncode == 0


@pytest.mark.parametrize("branches", [["b"], ["b", "c"]])
def test_a_secret_in_a_merge_is_found(repository, branches):
    for name in branches:
        repository.branch(name)
    repository.merge(*branches, text="fine\n")
    assert script("secret-scan.sh", cwd=repository.folder).returncode == 0
    for name in ("d", "e")[: len(branches)]:
        repository.branch(name)
    names = ("d", "e")[: len(branches)]
    repository.merge(*names, text=f"key = '{TOKEN}'\n")
    repository.commit("a.txt", "fine\n")
    assert script("secret-scan.sh", cwd=repository.folder).returncode == 1


def test_a_part_of_the_history_is_not_enough(repository, tmp_path):
    repository.commit("a.txt", "two\n")
    source = f"file://{repository.folder}"
    repository.git("clone", "--depth=1", source, str(tmp_path / "part"))
    result = script("secret-scan.sh", cwd=tmp_path / "part")
    assert result.returncode == 1
    assert "not complete" in result.stderr

"""Try the tools on the invented catalog, as a reader of the handbook does."""

import re
import subprocess
import sys

import pytest

from depositarai.operations.shared.paths import repository_root

ROOT = repository_root()
# The reader has no packages.
PYTHON = f"'{sys.executable}' -I -S"
TRY_FIELDS = f"{PYTHON} scripts/depositarai.py try-fields"


def run(script):
    return subprocess.run(
        ["bash", "-ec", script],
        cwd=ROOT,
        text=True,
        capture_output=True,
        timeout=60,
        check=False,
    )


@pytest.mark.parametrize("page", ["try-it.md", "try-it.zh-TW.md"])
def test_the_commands_of_the_handbook_say_what_it_quotes(tmp_path, page):
    text = (ROOT / "docs/guide" / page).read_text()
    text = text.split('try-the-tools-without-a-website"></a>')[-1]
    text = text.split("## Try the tools without a website\n")[-1]
    blocks = re.findall(r"^```(\w+)\n(.*?)^```$", text, re.M | re.S)
    commands = "".join(block for kind, block in blocks if kind == "sh")
    for shown, here in (
        ("python3", PYTHON),
        ("../example", f"'{tmp_path}/example'"),
        ("../depositarAI", f"'{ROOT}'"),
    ):
        assert shown in commands
        commands = commands.replace(shown, here)
    result = run(commands)
    assert result.returncode == 0, result.stderr
    printed = iter(result.stdout.splitlines())
    quoted = "".join(block for kind, block in blocks if kind == "text")
    assert "Matches 2 Uncertain 3" in quoted
    for line in quoted.splitlines():
        assert line == "..." or line in printed, line


def test_an_existing_folder_stays_as_it_is(tmp_path):
    (tmp_path / "datasets.json").write_text("saved")
    result = run(f"{TRY_FIELDS} --example '{tmp_path}'")
    assert result.returncode == 1
    assert "exists already. Name a new one." in result.stderr
    [file] = tmp_path.iterdir()
    assert file.read_text() == "saved"


# Room for a part of the page, and for all but the catalog.
@pytest.mark.parametrize("blocks", [1, 20])
def test_a_full_disk_gives_one_line_and_allows_a_second_try(tmp_path, blocks):
    write = f"{TRY_FIELDS} --example '{tmp_path}/new'"
    result = run(f"ulimit -f {blocks}; {write}")
    assert result.returncode == 1
    assert len(result.stderr.splitlines()) == 1
    assert run(write).returncode == 0


@pytest.mark.parametrize("given", ["", "site.yaml", "site.yaml --example new"])
def test_it_takes_a_saved_page_or_writes_an_example(given):
    result = run(f"{TRY_FIELDS} {given}")
    assert result.returncode == 2
    assert (
        "give site.yaml and a saved page, or only --example" in result.stderr
    )

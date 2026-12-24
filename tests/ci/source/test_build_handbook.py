"""Check the pages of the Chinese handbook without running MkDocs."""

import os
import subprocess

import pytest

from depositarai.operations.shared.paths import repository_root

SCRIPT = repository_root() / "scripts/ci/source/build-handbook.sh"
# It stands in for Python and keeps the pages that MkDocs would get.
KEEP_PAGES = '#!/bin/sh\ncp -r "$HANDBOOK_CHINESE/." "$PAGES"\n'
CHANGED = "english_changed: true"


def build(tmp_path, pages):
    guide = tmp_path / "docs/guide/operations"
    guide.mkdir(parents=True)
    for name, text in pages.items():
        (tmp_path / "docs/guide" / name).write_text(text)
    python = tmp_path / "bin/python3"
    python.parent.mkdir()
    python.write_text(KEEP_PAGES)
    python.chmod(0o700)
    path = f"{python.parent}:{os.environ['PATH']}"
    built = tmp_path / "built"
    built.mkdir()
    result = subprocess.run(
        ["bash", SCRIPT, tmp_path / "site"],
        cwd=tmp_path,
        env={**os.environ, "PATH": path, "PAGES": str(built)},
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout, built


def test_a_translation_that_is_behind_gets_a_note_and_a_warning(tmp_path):
    # printf '# Alarms\n' | git hash-object --stdin | cut -c1-12
    current = "<!-- English: eba536c8e386 -->\n"
    output, built = build(
        tmp_path,
        {
            "good.md": "# Alarms\n",
            "good.zh-TW.md": f"# 告警\n\n{current}",
            "operations/old.md": "# Alarms\n",
            "operations/old.zh-TW.md": f"{current}# 告警\n",
            "new.md": "# New\n",
        },
    )
    assert (built / "good.md").read_text() == f"# 告警\n\n{current}"
    old = (built / "operations/old.md").read_text()
    assert CHANGED in old and "# 告警" in old
    warning = "::warning file=docs/guide/operations/old.zh-TW.md::"
    assert output.count("::warning") == 1
    assert warning in output and current.strip() in output
    new = (built / "new.md").read_text()
    assert new.startswith("---\nuntranslated: true\n") and "# New" in new
    assert not list(built.rglob("*.zh-TW.md"))


@pytest.mark.parametrize("already_there", ["folder", "link"])
def test_the_website_goes_only_into_a_new_folder(tmp_path, already_there):
    folder = tmp_path / ("site" if already_there == "folder" else "other")
    folder.mkdir()
    if already_there == "link":
        (tmp_path / "site").symlink_to(folder)
    with pytest.raises(subprocess.CalledProcessError):
        build(tmp_path, {"a.md": "# A\n"})
    assert not any(folder.iterdir())
    assert not any((tmp_path / "built").iterdir())


def test_links_between_chinese_pages_work_on_the_website(tmp_path):
    link = "[告警](operations/alarms.zh-TW.md#grafana)"
    _, built = build(tmp_path, {"a.md": "# A\n", "a.zh-TW.md": f"{link}\n"})
    assert (
        "[告警](operations/alarms.md#grafana)" in (built / "a.md").read_text()
    )

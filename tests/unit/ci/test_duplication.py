import re
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path

import pytest

from scripts.ci import duplication

pytestmark = [
    pytest.mark.integration,
    pytest.mark.dedicated,
    pytest.mark.duplication,
]

ADAPTER = Path(duplication.__file__).resolve()
PYTHON = """\
def build_record(source, destination, metadata, options):
    record = {"destination": destination, "metadata": metadata, "jobs": []}
    for key, value in source.items():
        if key not in options.allowed or not isinstance(value, str):
            continue
        normalized = value.strip().replace("fixture", "sample").casefold()
        if normalized and normalized not in options.skipped:
            record["jobs"].append({"key": key, "value": normalized})
    record["jobs"].sort(key=lambda item: item["key"])
    return record
"""
TYPESCRIPT = """\
export function readRecord(value: string, known: Set<string>): string[] {
  const entries = value.split(',');
  const result: string[] = [];
  for (const entry of entries) {
    const key = entry.trim().toLowerCase();
    if (key.length > 0 && known.has(key)) {
      result.push(key);
    }
  }
  const unique = new Set(result);
  return Array.from(unique).sort((left, right) => left.localeCompare(right));
}
"""
SHELL = """\
#!/usr/bin/env bash
set -euo pipefail
read_lines() {
    local input="$1" result="$2"
    local line prefix='fixture:'
    while IFS= read -r line; do
        if [[ "$line" == "$prefix"* && -n "${line#"$prefix"}" ]]; then
            printf '%s\\n' "${line#"$prefix"}" >> "$result"
        else
            printf 'ignored %s\\n' "$line" >&2
        fi
    done < "$input"
    sort -u "$result"
}
read_lines "$@"
"""


class DuplicationTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.repo = Path(scratch.name)
        self.git("init", "-q")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.test")
        self.baseline = self.repo / duplication.BASELINE
        self.write(duplication.BASELINE, "{}\n")
        self.write("search/original.py", PYTHON)
        self.commit()

    def git(self, *args):
        return duplication.git(self.repo, *args).decode().strip()

    def write(self, path, source):
        file = self.repo / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(source, encoding="utf-8")

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-qm", "Fixture changes")
        return self.git("rev-parse", "HEAD")

    def run_ratchet(self, base, *args):
        return subprocess.run(
            [
                sys.executable,
                "-I",
                "-S",
                "-B",
                str(ADAPTER),
                "--base",
                base,
                *args,
            ],
            cwd=self.repo,
            text=True,
            capture_output=True,
            check=False,
        )

    def record_existing_clone(self):
        self.write("search/peer.py", PYTHON)
        revision = self.commit()
        reports, occurrences = duplication.scan(self.repo, revision)
        self.assertEqual(len(reports), 1)
        duplication.write_baseline(
            self.baseline, Counter(clone.key for clone in occurrences)
        )
        return self.commit()

    def test_new_clone_fails_in_each_language(self):
        cases = (
            ("search/peer.py", "search/original.py", PYTHON),
            ("web/src/peer.tsx", "web/src/original.ts", TYPESCRIPT),
            ("deploy/peer.sh", "scripts/original.sh", SHELL),
        )
        for _, original, source in cases:
            self.write(original, source)
        base = self.commit()
        for peer, _, source in cases:
            self.write(peer, source)
        self.commit()
        result = self.run_ratchet(base)
        self.assertEqual(result.returncode, 1, result.stderr)
        diagnostics = result.stdout.splitlines()
        self.assertEqual(len(diagnostics), len(cases))
        for (peer, _, _), diagnostic in zip(
            sorted(cases), diagnostics, strict=True
        ):
            self.assertRegex(diagnostic, rf"\A{re.escape(peer)}:\d+-\d+\Z")

    def test_untouched_clone_passes_after_its_lines_move(self):
        base = self.record_existing_clone()
        self.write("search/original.py", "# A new file header.\n\n" + PYTHON)
        self.commit()
        result = self.run_ratchet(base)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout, "")

    def test_baseline_remaps_a_touched_occurrence(self):
        base = self.record_existing_clone()
        # The trailing space changes the Git line and preserves the digest.
        edited = PYTHON.replace("    return record\n", "    return record \n")
        self.write("search/original.py", "# File header.\n\n" + edited)
        self.commit()
        result = self.run_ratchet(base)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout, "")

    def test_extra_occurrence_in_same_file_fails(self):
        base = self.record_existing_clone()
        self.write("search/peer.py", PYTHON + "\n\n" + PYTHON)
        self.commit()
        result = self.run_ratchet(base)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertRegex(result.stdout, r"\Asearch/peer\.py:1[34]-2[0-5]\n\Z")

    def test_removing_clone_prunes_both_occurrences(self):
        base = self.record_existing_clone()
        (self.repo / "search/peer.py").unlink()
        self.commit()
        result = self.run_ratchet(base)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("Remove stale clone exceptions", result.stderr)
        result = self.run_ratchet(base, "--prune")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.baseline.read_text(encoding="utf-8"), "{}\n")
        self.commit()
        result = self.run_ratchet(base)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_baseline_cannot_grow(self):
        base = self.git("rev-parse", "HEAD")
        self.write("search/peer.py", PYTHON)
        revision = self.commit()
        _, occurrences = duplication.scan(self.repo, revision)
        duplication.write_baseline(
            self.baseline, Counter(clone.key for clone in occurrences)
        )
        self.commit()
        result = self.run_ratchet(base)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(f"{duplication.BASELINE}:1-1\n", result.stdout)
        self.assertIn("search/peer.py:", result.stdout)

    def test_excluded_and_untracked_files_pass(self):
        base = self.git("rev-parse", "HEAD")
        self.write("search/tests/peer.py", PYTHON)
        self.write("search/generated/peer.py", PYTHON)
        self.write("deploy/charts/schemas/peer.sh", SHELL)
        self.write("scripts/original.sh", SHELL)
        self.commit()
        self.write("search/untracked.py", PYTHON)
        result = self.run_ratchet(base)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts.ci.source import duplication

ADAPTER = Path(duplication.__file__).resolve()
FIXTURES = Path(__file__).parents[1] / "fixtures"
PYTHON = (FIXTURES / "clone_example.py").read_text(encoding="utf-8")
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
SHELL = (FIXTURES / "clone_example.sh").read_text(encoding="utf-8")

WORKFLOW = """\
name: Fixture
runs:
  using: composite
  steps:
    - name: Prepare the asset catalogue
      uses: example/prepare
      with:
        catalogue: catalogue.json
        manifest: manifest.json
        destination: extracted
        integrity: verify
        retention: weekly
    - name: Publish the release summary
      shell: bash
      run: python3 scripts/summary.py --format json --output release.json
"""
HELM = """\
{{- if .Values.service.enabled }}
apiVersion: apps/v1
kind: Deployment
metadata:
  name: {{ include "fixture.fullname" . }}
spec:
  replicas: {{ .Values.service.replicas }}
  template:
    spec:
      containers:
        - name: fixture-service
          image: {{ .Values.service.image | quote }}
          imagePullPolicy: IfNotPresent
{{- end }}
"""
DOCKERFILE = """\
FROM example/base AS build
WORKDIR /workspace
COPY app.py ./app.py
COPY assets ./assets
ENV PYTHONUNBUFFERED=1
ENV ARTIFACT_ROOT=/workspace/assets
RUN python3 -m compileall -q app.py && python3 app.py --prepare-assets
RUN python3 app.py --bundle --manifest assets/manifest.json
USER app
ENTRYPOINT ["python3", "app.py", "--serve"]
"""
CSS = """\
.status-panel > .badge[aria-current="true"] {
  display: grid;
  grid-template-columns: minmax(8rem, 1fr) 3fr;
  align-items: center;
  gap: 0.75rem;
  color: var(--status-foreground);
  background-color: var(--status-background);
  border: 1px solid var(--status-border);
  border-radius: 0.5rem;
  margin-block-start: 1.25rem;
  padding: 0.75rem 1rem;
}
"""
PYTHON_TEST = PYTHON + "\n" + PYTHON.replace("record", "payload")
TYPESCRIPT_TEST = TYPESCRIPT + "\n" + TYPESCRIPT.replace("Record", "Entries")

NEW_SCOPE_CASES = (
    (
        ".github/workflows/peer.yml",
        ".github/actions/fixture/action.yml",
        WORKFLOW,
    ),
    ("deploy/compose/peer.yaml", "deploy/k3s/chart/fixture.yml", HELM),
    ("deploy/docker/peer/Dockerfile.fixture", "Dockerfile", DOCKERFILE),
    ("web/src/peer.css", "web/src/original.css", CSS),
    ("tests/test_peer.py", "tests/test_original.py", PYTHON_TEST),
    ("web/tests/peer.spec.ts", "web/src/original.test.tsx", TYPESCRIPT_TEST),
)


class DuplicationTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.repo = Path(scratch.name)
        self.git("init", "-q")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.test")
        self.write("src/depositarai/original.py", PYTHON)
        for path in (
            ".github/workflows/scope.yml",
            "deploy/scope.yaml",
            "scripts/scope.py",
            "tests/scope.py",
            "web/src/scope.test.ts",
            "web/src/scope.ts",
            "web/tests/scope.ts",
            "web/acceptance/scope.ts",
        ):
            self.write(path, "")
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

    def run_ratchet(self, base):
        return subprocess.run(
            [
                sys.executable,
                "-I",
                "-S",
                "-B",
                str(ADAPTER),
                "--base",
                base,
            ],
            cwd=self.repo,
            text=True,
            capture_output=True,
            check=False,
        )

    def record_existing_clone(self):
        self.write("src/depositarai/peer.py", PYTHON)
        revision = self.commit()
        reports, _ = duplication.scan(self.repo, revision)
        self.assertEqual(len(reports), 1)
        return revision

    def assert_passes(self, base):
        result = self.run_ratchet(base)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout, "")

    def assert_fails(self, base, diagnostic):
        result = self.run_ratchet(base)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertRegex(result.stdout, diagnostic)

    def test_new_clone_fails_in_each_language(self):
        cases = (
            ("src/depositarai/peer.py", "src/depositarai/original.py", PYTHON),
            ("web/src/peer.tsx", "web/src/original.ts", TYPESCRIPT),
            ("deploy/peer.sh", "scripts/original.sh", SHELL),
            *NEW_SCOPE_CASES,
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

    def test_inherited_clones_pass_in_each_scope(self):
        for peer, original, source in NEW_SCOPE_CASES:
            self.write(original, source)
            self.write(peer, source)
        base = self.commit()
        _, occurrences = duplication.scan(self.repo, base)
        self.assertEqual(
            {clone.path for clone in occurrences},
            {
                path
                for peer, original, _ in NEW_SCOPE_CASES
                for path in (peer, original)
            },
        )
        for peer, _, source in NEW_SCOPE_CASES:
            first, second, rest = source.split("\n", 2)
            self.write(peer, f"{first}\n{second} \n{rest}")
        self.commit()
        result = self.run_ratchet(base)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_short_test_clones_pass(self):
        base = self.git("rev-parse", "HEAD")
        self.write("tests/test_original.py", PYTHON)
        self.write("tests/test_peer.py", PYTHON)
        self.write("web/src/original.ts", TYPESCRIPT)
        self.write("web/src/peer.test.tsx", TYPESCRIPT)
        self.write("web/tests/peer.spec.ts", TYPESCRIPT)
        self.commit()
        result = self.run_ratchet(base)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_untouched_clone_passes_after_its_lines_move(self):
        base = self.record_existing_clone()
        self.write(
            "src/depositarai/original.py", "# A new file header.\n\n" + PYTHON
        )
        self.commit()
        result = self.run_ratchet(base)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout, "")

    def test_an_edited_line_keeps_an_inherited_clone(self):
        base = self.record_existing_clone()
        # The trailing space changes the Git line and preserves the digest.
        edited = PYTHON.replace("    return record\n", "    return record \n")
        self.write(
            "src/depositarai/original.py", "# File header.\n\n" + edited
        )
        self.commit()
        result = self.run_ratchet(base)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout, "")

    def test_extra_occurrence_in_same_file_fails(self):
        base = self.record_existing_clone()
        self.write("src/depositarai/peer.py", PYTHON + "\n\n" + PYTHON)
        self.commit()
        result = self.run_ratchet(base)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertRegex(
            result.stdout, r"\Asrc/depositarai/peer\.py:1[34]-2[0-5]\n\Z"
        )

    def test_removing_one_clone_does_not_allow_another(self):
        self.write("scripts/original.sh", SHELL)
        base = self.record_existing_clone()
        (self.repo / "src/depositarai/peer.py").unlink()
        self.commit()
        self.assert_passes(base)
        self.write("scripts/peer.sh", SHELL)
        self.commit()
        self.assert_fails(base, r"\Ascripts/peer\.sh:\d+-\d+\n\Z")

    def test_a_removed_clone_cannot_return(self):
        self.record_existing_clone()
        (self.repo / "src/depositarai/peer.py").unlink()
        base = self.commit()
        self.write("src/depositarai/peer.py", PYTHON)
        self.commit()
        self.assert_fails(base, r"\Asrc/depositarai/peer\.py:\d+-\d+\n\Z")

    def test_an_inherited_clone_follows_only_a_recognized_rename(self):
        base = self.record_existing_clone()
        self.git("mv", "src/depositarai/peer.py", "src/depositarai/moved.py")
        self.commit()
        self.assert_passes(base)
        # Rewritten beyond Git's similarity threshold, the file is new.
        filler = "".join(f"VALUE_{n} = {n * 7}\n" for n in range(200))
        self.write("src/depositarai/moved.py", PYTHON + filler)
        self.commit()
        self.assert_fails(base, r"\Asrc/depositarai/moved\.py:\d+-\d+\n\Z")

    def test_a_missing_merge_base_fails(self):
        base = self.record_existing_clone()
        self.git("checkout", "-q", "--orphan", "unrelated")
        self.commit()
        for ref in (base, "0" * 40, "origin/main"):
            with self.subTest(ref=ref):
                result = self.run_ratchet(ref)
                self.assertEqual(result.returncode, 2, result.stdout)
                self.assertIn("Could not read Git", result.stderr)

    def test_excluded_and_untracked_files_pass(self):
        base = self.git("rev-parse", "HEAD")
        self.write("src/depositarai/tests/peer.py", PYTHON)
        self.write("src/depositarai/generated/peer.py", PYTHON)
        self.write("deploy/charts/schemas/peer.sh", SHELL)
        self.write("scripts/original.sh", SHELL)
        self.commit()
        self.write("src/depositarai/untracked.py", PYTHON)
        result = self.run_ratchet(base)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

        (self.repo / "web/acceptance/scope.ts").unlink()
        self.commit()
        self.write("web/acceptance/untracked.ts", TYPESCRIPT)
        result = self.run_ratchet(base)
        self.assertEqual(result.returncode, 2)
        self.assertIn(
            "No tracked duplication source in: web/acceptance", result.stderr
        )

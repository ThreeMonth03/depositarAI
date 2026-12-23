"""Exercise the fast gate with real locked tools and isolated source trees."""

from __future__ import annotations

import hashlib
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import venv
from importlib.metadata import distribution
from pathlib import Path

import yaml

from depositarai.operations.shared.paths import repository_root

ROOT = repository_root()


LINT = ("bash", "scripts/ci/source/python-lint.sh", "check")
FORMAT = ("bash", "scripts/ci/source/python-lint.sh", "format")


class PythonLintGateTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="python-lint-gate-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.root = self.directory / "source"
        self.root.mkdir()
        for relative in (
            "conftest.py",
            "ruff.toml",
            "scripts/ci/source/python-lint.sh",
            "scripts/ci/source/lint_tool_policy.py",
            "dependencies/pyproject.toml",
            "dependencies/uv.lock",
            "scripts/ci/source/python-unused.sh",
        ):
            destination = self.root / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / relative, destination)
        (self.root / "deploy/docker").mkdir(parents=True)
        signatures = {
            "src/depositarai/catalog/metadata.py": "attrs",
            "src/depositarai/operations/metadata_sync/source.py": (
                "req, fp, code, msg, newurl"
            ),
            "src/depositarai/reranker/server.py": "message, explain",
            "src/depositarai/transport/http.py": "req, msg, newurl",
            "tests/operations/shared/test_runtime_helpers.py": (
                "exc_type, exc, traceback"
            ),
        }
        for relative, arguments in signatures.items():
            self.write(relative, f"def callback({arguments}):\n    pass\n")
        self.write("src/depositarai/example.py", "value = 1\n")
        self.write("src/depositarai/planning/__init__.py", "")
        self.write("src/depositarai/api/retrieval/__init__.py", "")
        self.write("src/depositarai/api/conversation/calendar.py", "")
        self.write("src/depositarai/api/conversation/engine.py", "")
        self.write("src/depositarai/api/worker.py", "")
        self.write("src/depositarai/scope.py", "")
        self.write("src/depositarai/operations/cli.py", "")
        self.write("src/depositarai/operations/config.py", "")
        self.write("src/depositarai/operations/state.py", "")
        self.write("src/depositarai/operations/shared/runtime_probe.py", "")
        self.write("src/depositarai/operations/shared/bounded_process.py", "")
        self.write("src/depositarai/operations/catalog/policy.py", "")
        self.write("src/depositarai/operations/catalog/transport.py", "")
        self.write("src/depositarai/operations/catalog/backend.py", "")
        self.write("tests/catalog/test_backend.py", "")
        self.write("src/depositarai/catalog/session.py", "")
        self.write("src/depositarai/catalog/build/builder.py", "")
        self.write("src/depositarai/catalog/metadata.py", "")
        self.write("src/depositarai/catalog/build/codec.py", "")
        self.write("src/depositarai/catalog/build/snapshot.py", "")
        self.write("src/depositarai/catalog/build/storage.py", "")
        self.write("src/depositarai/catalog/bundle.py", "")
        self.write("src/depositarai/catalog/importer.py", "")
        self.write("tests/api/shared/test_catalog_bundle.py", "")
        self.write("src/depositarai/api/shared/middleware.py", "")
        self.write("src/depositarai/http_server/__init__.py", "")
        self.write("src/depositarai/website_backend/app.py", "")
        self.write("src/depositarai/website_backend/trace.py", "")
        self.write("src/depositarai/website_backend/turn.py", "")
        self.write("tests/support/web_fixture.py", "")
        self.write("src/depositarai/tests/catalog_fixtures.py", "")
        self.write("tests/support/public_entry/__init__.py", "")
        self.write("tests/deployment/frontend/__init__.py", "")
        self.write("src/depositarai/quality/__init__.py", "")
        self.write("src/depositarai/trace/__init__.py", "")
        self.write(
            "src/depositarai/operations/documents/__init__.py",
            '"""Fixtures."""\n',
        )
        self.write("src/depositarai/operations/metadata_sync/sync.py", "")
        self.write(
            "src/depositarai/operations/deployment/public_entry/host.py", ""
        )
        self.write(
            "src/depositarai/operations/deployment/public_entry/profile.py", ""
        )
        self.environment = {
            **os.environ,
            "PATH": str(Path(sys.executable).parent)
            + os.pathsep
            + os.environ["PATH"],
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        result = self.run_command(*FORMAT)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    def write(self, relative, source):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")

    def snapshot(self):
        return {
            str(path.relative_to(self.root)): hashlib.sha256(
                path.read_bytes()
            ).hexdigest()
            for path in self.root.rglob("*")
            if path.is_file()
        }

    def run_command(self, *command):
        return subprocess.run(
            command,
            cwd=self.root,
            env=self.environment,
            capture_output=True,
            text=True,
            timeout=30,
        )

    def shadow_tool(self, name, *, package=False):
        marker = self.directory / f"{name}-shadow-called"
        source = (
            "from pathlib import Path\n"
            f"Path({str(marker)!r}).write_text('executed')\n"
            "print('[]')\n"
        )
        if package:
            self.write(f"{name}/__init__.py", "")
            self.write(f"{name}/__main__.py", source)
        else:
            self.write(f"{name}.py", source)
        return marker

    def assert_ruff_shadow_is_ignored(self, *, package):
        marker = self.shadow_tool("ruff", package=package)
        self.write("src/depositarai/example.py", "import os\n")
        before = self.snapshot()
        result = self.run_command(*LINT)
        self.assertNotEqual(0, result.returncode)
        self.assertIn("F401", result.stdout)
        self.assertFalse(marker.exists())
        self.assertEqual(before, self.snapshot())

        # Passes the rule check, so only the format check can refuse it.
        self.write("src/depositarai/example.py", "value=1\n")
        before = self.snapshot()
        result = self.run_command(*LINT)
        self.assertNotEqual(0, result.returncode)
        self.assertIn("src/depositarai/example.py", result.stdout)
        self.assertIn("would be reformatted", result.stdout.lower())
        self.assertFalse(marker.exists())
        self.assertEqual(before, self.snapshot())

        result = self.run_command(*FORMAT)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        after = self.snapshot()
        self.assertEqual(
            {"src/depositarai/example.py"},
            {name for name in before if before[name] != after[name]},
        )
        self.assertEqual(
            "value = 1\n",
            (self.root / "src/depositarai/example.py").read_text(),
        )
        self.assertFalse(marker.exists())

    def test_ruff_module_shadow_does_not_replace_real_tools(self):
        self.assert_ruff_shadow_is_ignored(package=False)

    def test_ruff_package_shadow_does_not_replace_real_tools(self):
        self.assert_ruff_shadow_is_ignored(package=True)

    def test_vulture_shadow_does_not_replace_any_unused_check(self):
        marker = self.shadow_tool("vulture")
        self.write(
            "src/depositarai/unused_example.py",
            "def component(unread_probe):\n    return 1\n",
        )
        before = self.snapshot()
        result = self.run_command("bash", "scripts/ci/source/python-unused.sh")
        self.assertEqual(3, result.returncode, result.stdout + result.stderr)
        self.assertIn("unused variable 'unread_probe'", result.stdout)
        self.assertFalse(marker.exists())
        self.assertEqual(before, self.snapshot())

        (self.root / "src/depositarai/unused_example.py").unlink()
        before = self.snapshot()
        result = self.run_command("bash", "scripts/ci/source/python-unused.sh")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("Python unused-code checks passed.", result.stdout)
        self.assertFalse(marker.exists())
        self.assertEqual(before, self.snapshot())

    def test_source_metadata_does_not_replace_locked_tool_versions(self):
        for name in ("complexipy", "ruff", "vulture"):
            self.write(
                f"{name}-0.dist-info/METADATA",
                f"Metadata-Version: 2.1\nName: {name}\nVersion: 0\n",
            )
        before = self.snapshot()
        result = self.run_command(*LINT)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertEqual(before, self.snapshot())

    def test_isolated_tools_do_not_write_bytecode_to_their_environment(self):
        environment = self.directory / "copied-tool-environment"
        venv.EnvBuilder(with_pip=False).create(environment)
        interpreter = environment / "bin/python3"
        purelib = subprocess.check_output(
            [
                str(interpreter),
                "-I",
                "-B",
                "-c",
                "import sysconfig; print(sysconfig.get_path('purelib'))",
            ],
            text=True,
        ).strip()
        for name in ("complexipy", "ruff", "vulture", "tomli"):
            spec = importlib.util.find_spec(name)
            if spec is None:
                continue
            shutil.copytree(
                Path(spec.origin).parent,
                Path(purelib) / name,
                ignore=shutil.ignore_patterns("__pycache__"),
            )
            package = distribution(name)
            metadata = next(
                path.parts[0]
                for path in package.files
                if path.parts[0].endswith(".dist-info")
            )
            shutil.copytree(
                package.locate_file(metadata), Path(purelib) / metadata
            )
        ruff = interpreter.parent / "ruff"
        self.environment["PATH"] = (
            str(interpreter.parent) + os.pathsep + self.environment["PATH"]
        )
        for command in (
            LINT,
            (
                "bash",
                "scripts/ci/source/python-lint.sh",
                "ruff-check",
                "src/depositarai/example.py",
            ),
        ):
            result = self.run_command(*command)
            self.assertNotEqual(0, result.returncode)
            self.assertIn("make ci-dev LANES=lint", result.stderr)

        shutil.copy2(Path(sys.executable).parent / "ruff", ruff)
        before = self.snapshot()
        result = self.run_command(*LINT)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertFalse(list(environment.rglob("__pycache__")))
        self.assertEqual(before, self.snapshot())

    def test_lint_accepts_valid_source_without_mutation(self):
        before = self.snapshot()
        result = self.run_command(*LINT)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("Python unused-code checks passed.", result.stdout)
        self.assertEqual(before, self.snapshot())
        self.assertFalse(list(self.root.rglob(".ruff_cache")))

    def test_each_real_tool_failure_is_read_only(self):
        cases = (
            ("import os\n", "F401"),
            ("value=1\n", "would be reformatted"),
            (
                "class Example:\n    def run(self, unread_probe):\n"
                "        return 1\n",
                "unused variable 'unread_probe'",
            ),
        )
        for source, diagnostic in cases:
            with self.subTest(diagnostic=diagnostic):
                self.write("src/depositarai/example.py", source)
                before = self.snapshot()
                result = self.run_command(*LINT)
                self.assertNotEqual(0, result.returncode)
                self.assertIn(diagnostic, result.stdout + result.stderr)
                self.assertEqual(before, self.snapshot())

    def test_format_is_an_explicit_source_mutation(self):
        self.write("src/depositarai/example.py", "value=1\n")
        before = self.snapshot()
        result = self.run_command(*FORMAT)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        after = self.snapshot()
        changed = {name for name in before if before[name] != after[name]}
        self.assertEqual({"src/depositarai/example.py"}, changed)
        self.assertEqual(
            "value = 1\n",
            (self.root / "src/depositarai/example.py").read_text(),
        )
        self.assertNotIn("Python unused-code checks passed.", result.stdout)

    def test_complexity_anywhere_in_the_product_fails(self):
        source = "def choose(value):\n" + "".join(
            f"    if value == {index}:\n        return {index}\n"
            for index in range(10)
        )
        self.write("src/depositarai/legacy.py", source + "    return -1\n")
        formatted = self.run_command(*FORMAT)
        self.assertEqual(0, formatted.returncode, formatted.stderr)
        for relative in (
            "src/depositarai/operations/deployment/gateway/new_step.py",
            "tests/new_feature/test_new.py",
            "scripts/new_tool.py",
            "src/depositarai/legacy.py",
        ):
            with self.subTest(path=relative):
                path = self.root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                if path != self.root / "src/depositarai/legacy.py":
                    shutil.move(self.root / "src/depositarai/legacy.py", path)
                before = self.snapshot()
                result = self.run_command(*LINT)
                self.assertNotEqual(0, result.returncode)
                self.assertIn(relative + ":1:5", result.stdout)
                self.assertIn("C901", result.stdout)
                self.assertEqual(before, self.snapshot())
                if path != self.root / "src/depositarai/legacy.py":
                    shutil.move(path, self.root / "src/depositarai/legacy.py")

    def lint_export(self):
        command = [
            "uv",
            "export",
            "--project",
            "dependencies",
            "--frozen",
            "--no-python-downloads",
            "--only-group",
            "lint",
        ]
        return subprocess.check_output(command, cwd=ROOT, text=True)

    def substitute_lint_export(self, content):
        resolved = self.directory / "requirements.txt"
        resolved.write_text(content)
        directory = self.directory / "uv-shim"
        directory.mkdir(exist_ok=True)
        shim = directory / "uv"
        shim.write_text(f'#!/usr/bin/env bash\ncat -- "{resolved}"\n')
        shim.chmod(0o700)
        if not self.environment["PATH"].startswith(
            str(directory) + os.pathsep
        ):
            self.environment["PATH"] = (
                str(directory) + os.pathsep + self.environment["PATH"]
            )

    def test_pre_commit_hooks_use_the_ci_lint_entrypoint(self):
        config = yaml.safe_load(
            (ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8")
        )
        (repo,) = config["repos"]
        self.assertEqual("local", repo["repo"])
        self.assertEqual(
            {"ruff-check", "ruff-format"},
            {hook["id"] for hook in repo["hooks"]},
        )
        for hook in repo["hooks"]:
            with self.subTest(hook=hook["id"]):
                self.assertEqual("system", hook["language"])
                self.assertEqual(
                    f"bash scripts/ci/source/python-lint.sh {hook['id']}",
                    hook["entry"],
                )
                self.assertFalse(hook.get("additional_dependencies"))
                self.assertFalse(hook.get("args"))

    def test_wrong_or_missing_tool_version_refuses_before_checks(self):
        for tool, replacement in (("ruff", "0"), ("vulture", None)):
            with self.subTest(tool=tool):
                source = self.lint_export()
                pattern = rf"(?m)^{tool}==[^\n]+\n(?:[ \t]+--hash=[^\n]+\n)+"
                if replacement is None:
                    source = re.sub(pattern, "", source)
                else:
                    source = re.sub(
                        rf"(?m)^({tool}==)[^ ;]+",
                        rf"\g<1>{replacement}",
                        source,
                    )
                self.substitute_lint_export(source)
                before = self.snapshot()
                commands = [LINT]
                commands.extend(
                    (
                        "bash",
                        "scripts/ci/source/python-lint.sh",
                        mode,
                        "src/depositarai/example.py",
                    )
                    for mode in ("ruff-check", "ruff-format")
                )
                for command in commands:
                    result = self.run_command(*command)
                    self.assertNotEqual(0, result.returncode)
                    self.assertIn(
                        "Lint tool pins are missing"
                        if replacement is None
                        else "make ci-dev LANES=lint",
                        result.stderr,
                    )
                    self.assertNotIn("All checks passed!", result.stdout)
                    self.assertEqual(before, self.snapshot())

    def test_absent_tool_packages_refuse_without_installing(self):
        environment = self.directory / "empty-environment"
        venv.EnvBuilder(with_pip=False).create(environment)
        self.environment["PATH"] = (
            str(environment / "bin") + os.pathsep + self.environment["PATH"]
        )
        for name in ("complexipy", "ruff", "vulture"):
            pinned = distribution(name).version
            self.write(
                f"{name}-{pinned}.dist-info/METADATA",
                f"Metadata-Version: 2.1\nName: {name}\nVersion: {pinned}\n",
            )
        before = self.snapshot()
        result = self.run_command(*LINT)
        self.assertNotEqual(0, result.returncode)
        self.assertIn("make ci-dev LANES=lint", result.stderr)
        self.assertNotIn("All checks passed!", result.stdout)
        self.assertEqual(before, self.snapshot())


if __name__ == "__main__":
    unittest.main()

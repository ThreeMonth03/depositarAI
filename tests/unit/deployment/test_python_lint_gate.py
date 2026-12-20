"""Exercise the fast gate with real locked tools and isolated source trees."""

from __future__ import annotations

import hashlib
import importlib.util
import json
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

ROOT = Path(__file__).resolve().parents[3]
MODULE = "tests.unit.deployment.test_python_lint_gate"


class PythonLintGateTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="python-lint-gate-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.root = self.directory / "source"
        self.root.mkdir()
        for relative in (
            "Makefile",
            "ruff.toml",
            "scripts/ci/python-lint.sh",
            "scripts/ci/lint_tool_policy.py",
            "scripts/ci/install-python-profile.sh",
            "scripts/ci/install_python_profile.py",
            "scripts/ci/python-profiles.json",
            "scripts/ci/tools.env",
            "dependencies/pyproject.toml",
            "dependencies/uv.lock",
            "scripts/ci/python-unused.sh",
            "scripts/ci/catalog_summary.py",
        ):
            destination = self.root / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / relative, destination)
        (self.root / "deploy/docker").mkdir(parents=True)
        signatures = {
            "search/catalog/metadata.py": "attrs",
            "search/operations/metadata/source.py": (
                "req, fp, code, msg, newurl"
            ),
            "search/reranker/server.py": "message, explain",
            "search/transport/http.py": "message, new_url",
            "tests/test_search_runtime_helpers.py": "exc_type, exc, traceback",
        }
        for relative, arguments in signatures.items():
            self.write(relative, f"def callback({arguments}):\n    pass\n")
        self.write("search/example.py", "value = 1\n")
        self.write("search/planning/__init__.py", "")
        self.write("search/api/retrieval/__init__.py", "")
        self.write("search/api/conversation/calendar.py", "")
        self.write("search/api/conversation/engine.py", "")
        self.write("search/api/worker.py", "")
        self.write("search/scope.py", "")
        self.write("search/operations/cli.py", "")
        self.write("search/operations/config.py", "")
        self.write("search/operations/doctor.py", "")
        self.write("search/operations/local_status.py", "")
        self.write("search/operations/state.py", "")
        self.write("search/operations/shared/runtime_probe.py", "")
        self.write("search/operations/shared/bounded_process.py", "")
        self.write("search/operations/catalog/policy.py", "")
        self.write("search/operations/catalog/transport.py", "")
        self.write(
            "search/operations/catalog/backend.py",
            "STAGED_FILES = ()\nBUILD_FILES = ()\n"
            'DATA_FILES = ("search/catalog/bundle.py",)\n',
        )
        self.write("search/operations/catalog/client_lease.py", "")
        self.write("tests/unit/catalog/test_backend.py", "")
        self.write("tests/unit/catalog/test_client_lease.py", "")
        self.write("search/catalog/session.py", "")
        self.write("search/catalog/build/builder.py", "")
        self.write("search/catalog/metadata.py", "")
        self.write("search/catalog/build/codec.py", "")
        self.write("search/catalog/build/snapshot.py", "")
        self.write("search/catalog/build/storage.py", "")
        self.write("search/catalog/bundle.py", "")
        self.write("search/catalog/importer.py", "")
        self.write("search/tests/test_catalog_bundle.py", "")
        self.write("search/api/shared/middleware.py", "")
        self.write("search/http/__init__.py", "")
        self.write("search/web/app.py", "")
        self.write("search/web/trace.py", "")
        self.write("search/web/turn.py", "")
        self.write("search/tests/web_fixture.py", "")
        self.write("search/tests/catalog_fixtures.py", "")
        self.write("search/tests/public_entry/__init__.py", "")
        self.write("tests/unit/deployment/frontend/__init__.py", "")
        self.write("search/quality/__init__.py", "")
        self.write("search/trace/__init__.py", "")
        self.write(
            "search/operations/deployment/candidate/batch/__init__.py", ""
        )
        self.write("search/operations/deployment/provider/__init__.py", "")
        self.write(
            "search/operations/documents/__init__.py", '"""Fixtures."""\n'
        )
        self.write("search/operations/jobs/archive.py", "")
        self.write("search/operations/metadata/sync.py", "")
        self.write("scripts/search_jobs.py", "")
        self.write("scripts/search_model_source.py", "")
        self.write("scripts/search_dictionary_permissions.py", "")
        self.write("search/operations/deployment/frontend/policy.py", "")
        self.write("search/operations/deployment/frontend/traces.py", "")
        self.write("search/operations/deployment/images/build.py", "")
        self.write("search/operations/deployment/source_bundle.py", "")
        self.write("search/operations/deployment/release/runtime.py", "")
        self.write("search/operations/deployment/inference.py", "")
        self.write("search/operations/deployment/runtime_docker.py", "")
        self.write("search/operations/deployment/inference_runtime.py", "")
        self.write("search/operations/deployment/gpu/__init__.py", "")
        self.write("search/operations/deployment/credentials.py", "")
        self.write("search/operations/deployment/gateway/probe_runtime.py", "")
        self.write("search/operations/deployment/gateway/activation.py", "")
        self.write("tests/unit/deployment/gateway/test_activation.py", "")
        self.write("tests/unit/deployment/test_inference.py", "")
        self.write("tests/unit/deployment/release/test_host.py", "")
        self.write("search/operations/deployment/payload/contract.py", "")
        self.write("search/operations/deployment/payload/plan.py", "")
        self.write("search/operations/deployment/payload/archive.py", "")
        self.write("search/operations/deployment/payload/export.py", "")
        self.write("search/operations/deployment/payload/restore.py", "")
        self.write("search/operations/deployment/public_entry/host.py", "")
        self.write("search/operations/deployment/public_entry/profile.py", "")
        self.environment = {
            **os.environ,
            "PATH": str(Path(sys.executable).parent)
            + os.pathsep
            + os.environ["PATH"],
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        result = self.run_command("make", "format")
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
        self.write("search/example.py", "import os\n")
        before = self.snapshot()
        result = self.run_command("make", "lint")
        self.assertNotEqual(0, result.returncode)
        self.assertIn("F401", result.stdout)
        self.assertFalse(marker.exists())
        self.assertEqual(before, self.snapshot())

        # Passes the rule check, so only the format check can refuse it.
        self.write("search/example.py", "value=1\n")
        before = self.snapshot()
        result = self.run_command("make", "lint")
        self.assertNotEqual(0, result.returncode)
        self.assertIn("search/example.py", result.stdout)
        self.assertIn("would be reformatted", result.stdout.lower())
        self.assertFalse(marker.exists())
        self.assertEqual(before, self.snapshot())

        result = self.run_command("make", "format")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        after = self.snapshot()
        self.assertEqual(
            {"search/example.py"},
            {name for name in before if before[name] != after[name]},
        )
        self.assertEqual(
            "value = 1\n", (self.root / "search/example.py").read_text()
        )
        self.assertFalse(marker.exists())

    def test_ruff_module_shadow_does_not_replace_real_tools(self):
        self.assert_ruff_shadow_is_ignored(package=False)

    def test_ruff_package_shadow_does_not_replace_real_tools(self):
        self.assert_ruff_shadow_is_ignored(package=True)

    def test_vulture_shadow_does_not_replace_any_unused_check(self):
        marker = self.shadow_tool("vulture")
        self.write(
            "search/unused_example.py",
            "def component(unread_probe):\n    return 1\n",
        )
        before = self.snapshot()
        result = self.run_command("bash", "scripts/ci/python-unused.sh")
        self.assertEqual(3, result.returncode, result.stdout + result.stderr)
        self.assertIn("unused variable 'unread_probe'", result.stdout)
        self.assertFalse(marker.exists())
        self.assertEqual(before, self.snapshot())

        (self.root / "search/unused_example.py").unlink()
        before = self.snapshot()
        result = self.run_command("bash", "scripts/ci/python-unused.sh")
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
        result = self.run_command("make", "lint")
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
            ("make", "lint"),
            (
                "bash",
                "scripts/ci/python-lint.sh",
                "ruff-check",
                "search/example.py",
            ),
        ):
            result = self.run_command(*command)
            self.assertNotEqual(0, result.returncode)
            self.assertIn("Install the locked Ruff binary", result.stderr)

        shutil.copy2(Path(sys.executable).parent / "ruff", ruff)
        before = self.snapshot()
        result = self.run_command("make", "lint")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertFalse(list(environment.rglob("__pycache__")))
        self.assertEqual(before, self.snapshot())

    def test_lint_accepts_valid_source_without_mutation(self):
        before = self.snapshot()
        result = self.run_command("make", "lint")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("Python unused-code checks passed.", result.stdout)
        self.assertEqual(before, self.snapshot())
        self.assertFalse(list(self.root.rglob(".ruff_cache")))

    def test_each_real_tool_failure_is_read_only(self):
        cases = (
            ("import os\n", "F401"),
            ("value=1\n", "would be reformatted"),
            (
                "def component(unread_probe):\n    return 1\n",
                "unused variable 'unread_probe'",
            ),
        )
        for source, diagnostic in cases:
            with self.subTest(diagnostic=diagnostic):
                self.write("search/example.py", source)
                before = self.snapshot()
                result = self.run_command("make", "lint")
                self.assertNotEqual(0, result.returncode)
                self.assertIn(diagnostic, result.stdout + result.stderr)
                self.assertEqual(before, self.snapshot())

    def test_format_is_an_explicit_source_mutation(self):
        self.write("search/example.py", "value=1\n")
        self.write("search/catalog/bundle.py", "pinned=1\n")
        before = self.snapshot()
        result = self.run_command("make", "format")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        after = self.snapshot()
        changed = {name for name in before if before[name] != after[name]}
        self.assertEqual({"search/example.py"}, changed)
        self.assertEqual(
            "value = 1\n", (self.root / "search/example.py").read_text()
        )
        self.assertNotIn("Python unused-code checks passed.", result.stdout)

    def test_complexity_anywhere_in_the_product_fails(self):
        source = "def choose(value):\n" + "".join(
            f"    if value == {index}:\n        return {index}\n"
            for index in range(10)
        )
        self.write("search/legacy.py", source + "    return -1\n")
        formatted = self.run_command("make", "format")
        self.assertEqual(0, formatted.returncode, formatted.stderr)
        for relative in (
            "search/operations/deployment/gateway/new_step.py",
            "tests/unit/new_feature/test_new.py",
            "scripts/new_tool.py",
            "search/legacy.py",
        ):
            with self.subTest(path=relative):
                path = self.root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                if path != self.root / "search/legacy.py":
                    shutil.move(self.root / "search/legacy.py", path)
                before = self.snapshot()
                result = self.run_command("make", "lint")
                self.assertNotEqual(0, result.returncode)
                self.assertIn(relative + ":1:5", result.stdout)
                self.assertIn("C901", result.stdout)
                self.assertEqual(before, self.snapshot())
                if path != self.root / "search/legacy.py":
                    shutil.move(path, self.root / "search/legacy.py")

    def lint_export(self, *, ci=False):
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
        if ci:
            command += ["--only-group", "lint-ci"]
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
                    f"bash scripts/ci/python-lint.sh {hook['id']}",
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
                commands = [("make", "lint")]
                commands.extend(
                    (
                        "bash",
                        "scripts/ci/python-lint.sh",
                        mode,
                        "search/example.py",
                    )
                    for mode in ("ruff-check", "ruff-format")
                )
                for command in commands:
                    result = self.run_command(*command)
                    self.assertNotEqual(0, result.returncode)
                    self.assertIn(
                        "Lint tool pins are missing"
                        if replacement is None
                        else "Install the locked lint tools",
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
        result = self.run_command("make", "lint")
        self.assertNotEqual(0, result.returncode)
        self.assertIn("Install the locked lint tools", result.stderr)
        self.assertNotIn("All checks passed!", result.stdout)
        self.assertEqual(before, self.snapshot())

    def pip_capture(self, *, base_python=False, check_status=0):
        shim_directory = self.directory / "bin"
        shim_directory.mkdir()
        ledger = self.directory / "pip.json"
        shim = shim_directory / "python3"
        interpreter = (
            str(Path(sys.executable).resolve())
            if base_python
            else sys.executable
        )
        fixture = Path(__file__).with_name("fixtures") / "lint_pip_capture.py"
        shim.write_bytes(
            f"#!{sys.executable}\n".encode() + fixture.read_bytes()
        )
        shim.chmod(0o700)
        self.environment.update(
            PIP_CAPTURE_LEDGER=str(ledger),
            PIP_CAPTURE_CHECK_STATUS=str(check_status),
            PIP_CAPTURE_INTERPRETER=interpreter,
        )
        self.environment["PATH"] = (
            str(shim_directory) + os.pathsep + self.environment["PATH"]
        )
        return ledger

    def test_installer_uses_hashed_lint_export_without_api_packages(self):
        ledger = self.pip_capture()
        local_tools = {"complexipy", "ruff", "vulture", "tomli"}
        ci_tools = {
            "cfgv",
            "click",
            "distlib",
            "filelock",
            "grimp",
            "identify",
            "import-linter",
            "markdown-it-py",
            "mdurl",
            "nodeenv",
            "packaging",
            "pathspec",
            "platformdirs",
            "pre-commit",
            "pygments",
            "python-discovery",
            "pyyaml",
            "rich",
            "setuptools",
            "shellcheck-py",
            "virtualenv",
            "yamllint",
            "zizmor",
        }
        before = self.snapshot()
        for mode, expected in (
            ("install", local_tools),
            ("install-ci", local_tools | ci_tools),
        ):
            with self.subTest(mode=mode):
                ledger.unlink(missing_ok=True)
                result = self.run_command(
                    "bash", "scripts/ci/python-lint.sh", mode
                )
                self.assertEqual(
                    0, result.returncode, result.stdout + result.stderr
                )
                install, verify, *checks = map(
                    json.loads, ledger.read_text().splitlines()
                )
                self.assertEqual(["-I", "-B"], install["python_flags"])
                temporary = install["temporary"]
                self.assertEqual(
                    [
                        "install",
                        "--disable-pip-version-check",
                        "--no-deps",
                        "--require-hashes",
                        "--only-binary=:all:",
                        "--force-reinstall",
                        "-r",
                        temporary,
                    ],
                    install["arguments"],
                )
                self.assertEqual(verify, {"verify": temporary})
                pins = re.sub(
                    r"\\\n[ \t]+", "", install["requirements"]
                ).splitlines()
                self.assertEqual(
                    expected, {line.split("==", 1)[0] for line in pins}
                )
                exported = re.sub(
                    r"\\\n[ \t]+",
                    "",
                    self.lint_export(ci=mode == "install-ci"),
                ).splitlines()
                for line in pins:
                    self.assertIn(line, exported)
                    self.assertRegex(line, r" --hash=sha256:[a-f0-9]{64}$")
                self.assertEqual(
                    [{"python_flags": ["-I", "-B"], "arguments": ["check"]}]
                    if mode == "install-ci"
                    else [],
                    checks,
                )
                self.assertFalse(Path(temporary).exists())
                self.assertEqual(before, self.snapshot())

    def test_ci_installer_refuses_missing_ci_pin_before_pip(self):
        ledger = self.pip_capture()
        pattern = r"(?m)^import-linter==[^\n]+\n(?:[ \t]+--hash=[^\n]+\n)+"
        self.substitute_lint_export(
            re.sub(pattern, "", self.lint_export(ci=True))
        )
        result = self.run_command(
            "bash", "scripts/ci/python-lint.sh", "install-ci"
        )
        self.assertEqual(1, result.returncode)
        self.assertEqual(
            "Lint tool pins are missing from the existing lock.\n",
            result.stderr,
        )
        self.assertFalse(ledger.exists())

    def test_ci_installer_propagates_pip_check_failure(self):
        ledger = self.pip_capture(check_status=17)
        result = self.run_command(
            "bash", "scripts/ci/python-lint.sh", "install-ci"
        )
        self.assertEqual(17, result.returncode)
        install, verify, check = map(
            json.loads, ledger.read_text().splitlines()
        )
        self.assertEqual(verify, {"verify": install["temporary"]})
        self.assertEqual(["check"], check["arguments"])
        self.assertFalse(Path(install["temporary"]).exists())

    def test_installer_refuses_global_python_before_pip(self):
        ledger = self.pip_capture(base_python=True)
        before = self.snapshot()
        result = self.run_command(
            "bash", "scripts/ci/python-lint.sh", "install"
        )
        self.assertNotEqual(0, result.returncode)
        self.assertIn("virtual environment", result.stderr)
        self.assertFalse(ledger.exists())
        self.assertEqual(before, self.snapshot())


class PythonLintWorkflowTests(unittest.TestCase):
    def test_required_gate_rejects_every_unsuccessful_lint_outcome(self):
        source = (ROOT / ".github/workflows/ci.yml").read_text()
        jobs = dict(
            re.findall(
                r"(?m)^  ([a-z][a-z0-9-]*):\n(.*?)(?=^  [a-z][a-z0-9-]*:|\Z)",
                source.split("\njobs:\n", 1)[1],
                re.S,
            )
        )
        lint = jobs["lint"]
        validate = jobs["validate"]
        self.assertIn("run: bash scripts/ci/ci.sh lint", lint)
        makefile = (ROOT / "Makefile").read_text()
        lint_target = makefile.split("static-lint:\n", 1)[1].split("\n\n", 1)[
            0
        ]
        self.assertLess(
            lint_target.index(MODULE), lint_target.index("$(MAKE) lint")
        )
        self.assertIn("needs: prepare-ci-image", lint)
        self.assertIn("scripts/ci/ci-image-env.sh", lint)
        self.assertIn("persist-credentials: false", lint)
        self.assertIn(
            "needs: [lint, core-source, core-host, "
            "core-host-contracts, core-host-docker, core-api, "
            "web-static, image-policy, k3s-offline, python-coverage, "
            "prepare-ci-image]",
            validate,
        )
        self.assertIn("if: always()", validate)
        self.assertIn("LINT_RESULT: ${{ needs.lint.result }}", validate)
        command = 'test "$LINT_RESULT" = success'
        block = re.search(
            r"(?m)^        run: \|\n((?:          [^\n]*\n)+)", validate
        )
        self.assertIsNotNone(block)
        script = "\n".join(line[10:] for line in block.group(1).splitlines())
        self.assertIn(command, script)
        self.assertLess(
            validate.index(command),
            validate.index("*checkout-ci-image-source"),
        )
        for outcome in ("success", "failure", "cancelled", "skipped", ""):
            with self.subTest(outcome=outcome):
                result = subprocess.run(
                    ["bash", "-c", script],
                    env={
                        **os.environ,
                        "LINT_RESULT": outcome,
                        "SOURCE_RESULT": "success",
                        "HOST_RESULT": "success",
                        "HOST_CONTRACTS_RESULT": "success",
                        "HOST_DOCKER_RESULT": "success",
                        "API_RESULT": "success",
                        "WEB_STATIC_RESULT": "success",
                        "IMAGE_POLICY_RESULT": "success",
                        "K3S_RESULT": "success",
                        "COVERAGE_RESULT": "success",
                    },
                    capture_output=True,
                    timeout=5,
                )
                self.assertEqual(outcome == "success", result.returncode == 0)
        self.assertIn(
            "run: bash scripts/ci/ci.sh core-source", jobs["core-source"]
        )
        self.assertIn(
            "run: bash scripts/ci/ci.sh core-host-tests", jobs["core-host"]
        )
        self.assertIn(
            "run: bash scripts/ci/ci.sh core-host-runtime",
            jobs["core-host-contracts"],
        )
        self.assertIn("run: bash scripts/ci/ci.sh core-api", jobs["core-api"])
        self.assertIn("permissions:\n  contents: read", source)
        for job in (
            "private-website-oss-policy",
            "private-website-oss-gateway",
            "private-website-browser",
            "private-website",
        ):
            self.assertIn(job, jobs)

    def test_shell_entry_is_registered_with_existing_syntax_and_shellcheck(
        self,
    ):
        source = (ROOT / "scripts/ci/check-core-shell.sh").read_text()
        shell_files = source.split("shell_files=(", 1)[1].split(")", 1)[0]
        self.assertIn("scripts/ci/python-lint.sh", shell_files)
        self.assertIn('bash -n "$script"', source)
        result = subprocess.run(
            ["bash", "-n", str(ROOT / "scripts/ci/python-lint.sh")],
            capture_output=True,
            timeout=5,
        )
        self.assertEqual(0, result.returncode, result.stderr)


if __name__ == "__main__":
    unittest.main()

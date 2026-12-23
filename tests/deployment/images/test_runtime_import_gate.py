"""Test image-owned import smoke boundaries using only a fake Docker binary."""

from __future__ import annotations

import ast
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from depositarai.operations.shared.paths import repository_root
from scripts.ci.images import runtime_imports

ROOT = repository_root()
SCRIPT = ROOT / "scripts/ci/images/runtime-imports.sh"
IMAGE = "depositar-runtime:unit-test"
ROLE_MODULES = {
    "conversation": (
        "depositarai.api.conversation.app",
        "depositarai.api.conversation.worker",
        "depositarai.api.retrieval.engine",
        "depositarai.api.retrieval.worker",
        "depositarai.api.retrieval.pipeline",
        "depositarai.operations.shared.runtime_probe",
        "depositarai.secrets",
    ),
    "web": (
        "depositarai.website_backend.app",
        "depositarai.website_backend.redis_sessions",
        "depositarai.website_backend.sessions",
        "depositarai.website_backend.upstream",
        "depositarai.trace.worker",
        "depositarai.private_io",
        "depositarai.secrets",
    ),
}
CI_GATES = {
    "scripts/ci/images/check-api-image.sh": (('"$image"', "conversation"),),
    "scripts/ci/web/web-build.sh": (
        ("depositar-search-conversation:ci", "conversation"),
        ("depositar-search-web:ci", "web"),
    ),
}


class RuntimeImportGateTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(
            prefix="runtime-import-gate-test-"
        )
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.call_log = self.root / "docker-calls.jsonl"
        self.probe = self.root / "probe.py"
        fake_docker = self.bin / "docker"
        fake_docker.write_text(
            f"#!{sys.executable}\n"
            + (
                repository_root()
                / "tests/deployment/fixtures/record_runtime_imports.py"
            ).read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        fake_docker.chmod(0o700)
        self.environment = {
            **os.environ,
            "PATH": str(self.bin) + ":" + os.environ["PATH"],
            "DEPOSITAR_IMPORT_GATE_CALL_LOG": str(self.call_log),
            "DEPOSITAR_IMPORT_GATE_PROBE": str(self.probe),
        }

    def run_gate(self, *arguments: str, **environment: str):
        return subprocess.run(
            ["bash", str(SCRIPT), *arguments],
            cwd=ROOT,
            env={**self.environment, **environment},
            text=True,
            capture_output=True,
            timeout=10,
        )

    def calls(self) -> list[list[str]]:
        if not self.call_log.exists():
            return []
        return [
            json.loads(line) for line in self.call_log.read_text().splitlines()
        ]

    def option(self, arguments: list[str], name: str) -> str:
        self.assertEqual(1, arguments.count(name), arguments)
        index = arguments.index(name)
        self.assertLess(index + 1, len(arguments))
        return arguments[index + 1]

    def payload(self, role: str):
        previous_calls = len(self.calls())
        result = self.run_gate(IMAGE, role)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("fake Docker: imports accepted\n", result.stdout)
        self.assertEqual("", result.stderr)
        calls = self.calls()
        self.assertEqual(previous_calls + 1, len(calls))
        arguments = calls[-1]
        image_index = arguments.index(IMAGE)
        self.assertEqual(["-I", "-B", "-"], arguments[image_index + 1 : -1])
        self.assertEqual(role, arguments[-1])
        self.assertEqual(
            SCRIPT.with_name("runtime_imports.py").read_bytes(),
            self.probe.read_bytes(),
        )
        return arguments, ast.parse(self.probe.read_bytes())

    def test_current_roles_use_image_source_and_bounded_cpu_only_containers(
        self,
    ) -> None:
        for role in ROLE_MODULES:
            with self.subTest(role=role):
                arguments, _ = self.payload(role)
                options = arguments[: arguments.index(IMAGE)]
                self.assertEqual("run", options[0])
                self.assertIn("--rm", options)
                self.assertIn("--interactive", options)
                self.assertIn("--read-only", options)
                self.assertEqual("runc", self.option(options, "--runtime"))
                self.assertEqual("none", self.option(options, "--network"))
                self.assertEqual("ALL", self.option(options, "--cap-drop"))
                self.assertEqual(
                    "no-new-privileges", self.option(options, "--security-opt")
                )
                self.assertEqual(
                    f"{os.geteuid()}:{os.getegid()}",
                    self.option(options, "--user"),
                )
                self.assertEqual("2", self.option(options, "--cpus"))
                self.assertEqual("2g", self.option(options, "--memory"))
                self.assertEqual("96", self.option(options, "--pids-limit"))
                self.assertEqual(
                    "/tmp:rw,noexec,nosuid,nodev,size=32m,mode=1777",
                    self.option(options, "--tmpfs"),
                )
                self.assertEqual(
                    "/usr/local/bin/python",
                    self.option(options, "--entrypoint"),
                )
                forbidden = {
                    "--gpus",
                    "--device",
                    "--device-cgroup-rule",
                    "--privileged",
                    "--cap-add",
                    "--mount",
                    "--volume",
                    "--volumes-from",
                    "-v",
                    "--publish",
                    "--publish-all",
                    "-p",
                    "-P",
                    "--pid",
                    "--ipc",
                    "--env",
                    "--env-file",
                    "-e",
                }
                self.assertFalse(
                    any(
                        option.split("=", 1)[0] in forbidden
                        for option in options
                    )
                )
                self.assertNotIn("/app/depositarai", options)
                self.assertFalse(
                    any("docker.sock" in option for option in options)
                )

    def test_missing_extra_invalid_role_or_option_image_stops_before_docker(
        self,
    ) -> None:
        for arguments in (
            (),
            (IMAGE,),
            (IMAGE, "conversation", "extra"),
            (IMAGE, "unknown"),
            (IMAGE, "api"),
            (IMAGE, "reranker"),
            (IMAGE, "filtered"),
            (IMAGE, "API"),
            ("", "conversation"),
            ("--privileged", "conversation"),
        ):
            with self.subTest(arguments=arguments):
                result = self.run_gate(*arguments)
                self.assertEqual(64, result.returncode)
                self.assertNotEqual("", result.stderr)
                self.assertEqual("", result.stdout)
                self.assertEqual([], self.calls())

    def test_docker_failure_exit_codes_are_preserved(self) -> None:
        for code in (1, 23, 125):
            with self.subTest(exit_code=code):
                previous_calls = len(self.calls())
                result = self.run_gate(
                    IMAGE,
                    "conversation",
                    DEPOSITAR_IMPORT_GATE_EXIT_CODE=str(code),
                )
                self.assertEqual(code, result.returncode)
                self.assertEqual(previous_calls + 1, len(self.calls()))

    def test_copied_offline_code_is_rejected_without_importing_it(self):
        search_root = self.root / "image/search"
        search_root.mkdir(parents=True)
        for relative in ("operations/documents", "quality"):
            path = search_root / relative
            path.mkdir(parents=True)
            with (
                self.subTest(relative=relative),
                self.assertRaisesRegex(
                    AssertionError, "offline code in runtime image"
                ),
            ):
                runtime_imports.check_common_files(search_root)
            path.rmdir()
        (search_root / "operations/shared").mkdir()
        runtime_imports.check_common_files(search_root)

    def test_loaded_resource_batching_is_rejected_but_shared_probe_is_allowed(
        self,
    ):
        search_root = self.root / "image/search"
        module = "depositarai.operations.shared.runtime_probe"
        for relative in (
            "operations/documents/__init__.py",
            "operations/documents/batches.py",
            "operations/documents/derivation.py",
            "operations/documents/sets.py",
        ):
            with (
                self.subTest(relative=relative),
                self.assertRaisesRegex(
                    AssertionError, "offline implementation loaded"
                ),
            ):
                runtime_imports.check_loaded_modules(
                    {module: SimpleNamespace(__file__=search_root / relative)},
                    search_root,
                )
        probe = search_root / "operations/shared/runtime_probe.py"
        self.assertEqual(
            1,
            runtime_imports.check_loaded_modules(
                {module: SimpleNamespace(__file__=probe)}, search_root
            ),
        )

    def test_embedded_python_fixes_roles_roots_and_forbids_startup(
        self,
    ) -> None:
        _, tree = self.payload("conversation")
        declared_roles = [
            statement.value
            for statement in tree.body
            if isinstance(statement, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == "ROLES"
                for target in statement.targets
            )
        ]
        self.assertEqual(1, len(declared_roles))
        self.assertEqual(ROLE_MODULES, ast.literal_eval(declared_roles[0]))
        inserts = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Attribute)
            and isinstance(node.func.value.value, ast.Name)
            and node.func.value.value.id == "sys"
            and node.func.value.attr == "path"
            and node.func.attr == "insert"
        ]
        self.assertEqual(1, len(inserts))
        self.assertEqual(
            ["0", "PACKAGE_ROOT"],
            [ast.unparse(arg) for arg in inserts[0].args],
        )
        root_values = [
            statement.value
            for statement in tree.body
            if isinstance(statement, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == "PACKAGE_ROOT"
                for target in statement.targets
            )
        ]
        self.assertEqual(1, len(root_values))
        self.assertEqual("/app", ast.literal_eval(root_values[0]))
        forbidden_calls = {
            "create_app",
            "startup",
            "start_models",
            "load_model",
            "from_pretrained",
            "Ranker",
            "probe_models",
            "load_config",
            "from_environment",
            "read_secret",
            "Popen",
            "run",
            "system",
        }
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                name = (
                    node.func.id
                    if isinstance(node.func, ast.Name)
                    else node.func.attr
                    if isinstance(node.func, ast.Attribute)
                    else None
                )
                self.assertNotIn(name, forbidden_calls)

    def test_gateway_fixture_validates_then_reloads_the_selected_bff(self):
        from depositarai.operations.deployment.public_entry.profile import (
            PRIVATE_IPV4,
        )
        from tests.integration.public_entry.gateway_switch_fixture import (
            GatewaySwitchFixture,
        )
        from tests.support.public_entry_gateway import gateway_routes

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = SimpleNamespace(
                project="isolated",
                revisions=("first", "second"),
                compose_file=root / "entry.json",
                profile=SimpleNamespace(native_gateway_tls=root),
            )
            with patch(
                "depositarai.operations.deployment.tls.certificate_serial",
                return_value="AA",
            ):
                gateway = GatewaySwitchFixture(
                    config,
                    str(next(PRIVATE_IPV4[0].subnets(new_prefix=29))),
                    "fixture",
                    render_route=gateway_routes,
                )
            active = gateway.routes / "active.conf"
            gateway._write_route("active.conf", "first")
            previous = active.read_bytes()
            with patch.object(gateway, "_nginx", side_effect=AssertionError):
                with self.assertRaises(AssertionError):
                    gateway.switch("second")
            self.assertEqual(active.read_bytes(), previous)
            with (
                patch.object(gateway, "_nginx") as nginx,
                patch.object(gateway, "_wait_for_release") as wait,
            ):
                gateway.switch("second")
            self.assertNotEqual(active.read_bytes(), previous)
            self.assertEqual(active.read_bytes(), gateway.route_text["second"])
            self.assertEqual(
                [args.args[0] for args in nginx.call_args_list], ["-t", "-s"]
            )
            wait.assert_called_once_with("second")

    def test_product_ci_builds_gate_the_image_before_source_bind_tests(
        self,
    ) -> None:
        for relative, gates in CI_GATES.items():
            source = (ROOT / relative).read_text()
            for image, role in gates:
                with self.subTest(script=relative, role=role):
                    command = (
                        "bash scripts/ci/images/runtime-imports.sh "
                        + image
                        + " "
                        + shlex.quote(role)
                    )
                    self.assertEqual(
                        1,
                        sum(
                            line.strip() == command
                            for line in source.splitlines()
                        ),
                    )
                    before_gate = source[: source.index(command)]
                    target = (
                        "conversation-api" if role == "conversation" else "web"
                    )
                    self.assertIn(
                        f"registry.py bake {target} --load", before_gate
                    )
                    after_gate = source[source.index(command) + len(command) :]
                    if role == "web":
                        job = ROOT / "scripts/ci/web/test-search-web.sh"
                        steps = job.read_text()
                        self.assertLess(
                            steps.index('build_images "'),
                            steps.index('run_browser_fixture "'),
                        )
                        browser = ROOT / "scripts/ci/web/web-browser.sh"
                        self.assertIn(
                            "dst=/app/depositarai,readonly",
                            browser.read_text(),
                        )
                    else:
                        self.assertIn("docker run", after_gate)


if __name__ == "__main__":
    unittest.main()

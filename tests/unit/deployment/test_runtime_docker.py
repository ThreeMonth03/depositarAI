"""Exercise the shared runtime client without starting a Docker process."""

from pathlib import Path
import hashlib
import json
import subprocess
import sys
import unittest
from unittest import mock

from search.operations.deployment import inference, runtime_docker
from search.operations.deployment.images import build as image_build
from search.operations.deployment.candidate import probe


ROOT = Path(__file__).resolve().parents[3]


class RuntimeDockerTests(unittest.TestCase):
    def test_optional_input_preserves_arguments_and_environment(
        self,
    ):
        payload = b"PRIVATE_STDIN_SENTINEL"
        runner = mock.Mock(
            return_value=subprocess.CompletedProcess([], 0, b"ok", b"")
        )
        client = runtime_docker.Docker("/private-client", runner)
        environment = dict(client.environment)
        self.assertEqual(
            b"ok", client.call(["exec", "-i", "fixture"], input_bytes=payload)
        )
        arguments = runner.call_args.args[0]
        self.assertNotIn(payload.decode(), str(arguments))
        self.assertEqual(runner.call_args.kwargs["input_bytes"], payload)
        self.assertEqual(runner.call_args.kwargs["environment"], environment)
        self.assertNotIn(payload.decode(), str(environment))

    def test_invalid_input_never_starts_a_process_or_consumes_the_budget(self):
        runner = mock.Mock()
        client = runtime_docker.Docker("/private-client", runner)
        for payload in (
            "PRIVATE_STDIN_SENTINEL",
            bytearray(b"x"),
            b"x" * 4097,
            True,
        ):
            with self.subTest(kind=type(payload).__name__):
                with self.assertRaisesRegex(
                    runtime_docker.InferenceError, "^inference_input_invalid$"
                ):
                    client.call(["exec", "-i", "fixture"], input_bytes=payload)
        runner.assert_not_called()
        self.assertEqual(client.calls, 0)

    def test_query_bytes_reach_a_real_child_through_the_runtime_bridge_only(
        self,
    ):
        sentinel = "PRIVATE_STDIN_SENTINEL_測試"
        revision = "b" * 40
        program = (
            "\n"
            "import hashlib, json, os, sys\n"
            "payload = json.loads(sys.stdin.buffer.read(4097))\n"
            "text = payload['query']\n"
            "assert text not in repr(sys.argv)\n"
            "assert text not in repr(dict(os.environ))\n"
            "print(json.dumps({'result': {'revision': payload['revision'],\n"
            "    'input_sha256': hashlib.sha256(text.encode()).hexdigest()}, "
            "'context_used': {}}))\n"
        )
        calls = []

        def runner(arguments, *, timeout, environment, input_bytes):
            self.assertEqual(
                arguments[5:],
                [
                    "exec",
                    "-i",
                    "a" * 64,
                    "python",
                    "-I",
                    "-S",
                    "-B",
                    "-c",
                    probe._QUERY_SCRIPT,
                ],
            )
            self.assertNotIn(sentinel, str(arguments))
            self.assertNotIn(sentinel, str(environment))
            result = image_build._run(
                [sys.executable, "-I", "-S", "-B", "-c", program],
                timeout=timeout,
                environment=environment,
                input_bytes=input_bytes,
            )
            self.assertNotIn(sentinel, str(result.args))
            self.assertNotIn(sentinel.encode(), result.stdout + result.stderr)
            calls.append(result)
            return result

        docker = runtime_docker.Docker("/private-client", runner)
        result = probe.query(docker, "a" * 64, sentinel, revision)
        self.assertEqual(
            result["result"]["input_sha256"],
            hashlib.sha256(sentinel.encode()).hexdigest(),
        )
        self.assertEqual(len(calls), 1)

    def test_explicit_platform_inspection_preserves_default_call_shape(self):
        runner = mock.Mock(
            return_value=subprocess.CompletedProcess(
                [], 0, b'{"Id":"fixture"}', b""
            )
        )
        client = runtime_docker.Docker("/private-client", runner)
        client.inspect("fixture-tag", platform="linux/amd64")
        self.assertEqual(
            [
                "image",
                "inspect",
                "--platform",
                "linux/amd64",
                "--format",
                "{{json .}}",
                "fixture-tag",
            ],
            runner.call_args.args[0][5:],
        )
        for value in ("", "linux/arm64", "linux/amd64 --remote", True):
            with (
                self.subTest(value=value),
                self.assertRaises(runtime_docker.InferenceError),
            ):
                client.inspect("fixture-tag", platform=value)
        self.assertEqual(runner.call_count, 1)

    def test_runtime_client_owns_error_and_build_client_stays_separate(self):
        self.assertIs(inference.InferenceError, runtime_docker.InferenceError)
        self.assertEqual(
            "InferenceError", runtime_docker.InferenceError.__name__
        )
        self.assertIsNot(runtime_docker.Docker, image_build._Docker)

    def test_runner_timeouts_keep_the_closed_timeout_code_without_diagnostics(
        self,
    ):
        for error, code in (
            (
                subprocess.TimeoutExpired("PRIVATE_SENTINEL", 130),
                "inference_command_timeout",
            ),
            (
                image_build.ImageBuildError("image_build_command_timeout"),
                "inference_command_timeout",
            ),
            (
                image_build.ImageBuildError("image_build_output_limit"),
                "inference_command_failed",
            ),
            (
                ValueError("image_build_command_timeout"),
                "inference_command_failed",
            ),
            (OSError("PRIVATE_SENTINEL"), "inference_command_failed"),
        ):
            with self.subTest(error=type(error).__name__, code=code):
                runner = mock.Mock(side_effect=error)
                client = runtime_docker.Docker("/private-client", runner)
                with self.assertRaisesRegex(
                    runtime_docker.InferenceError, "^" + code + "$"
                ) as caught:
                    client.call(["info"], timeout=130)
                self.assertNotIn("PRIVATE_SENTINEL", str(caught.exception))
                self.assertEqual(runner.call_count, 1)

    def test_fresh_import_does_not_load_controllers_or_model_dependencies(
        self,
    ):
        script = (
            "\n"
            "import subprocess\n"
            "import sys\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "def forbidden_process(*args, **kwargs):\n"
            '    raise AssertionError("runtime client import started a '
            'process")\n'
            "subprocess.Popen = forbidden_process\n"
            "from search.operations.deployment import runtime_docker\n"
            "client = runtime_docker.Docker(\n"
            '    "/private-client",\n'
            "    lambda argv, **kwargs: subprocess.CompletedProcess(argv, 0, "
            'b"", b""),\n'
            ")\n"
            "assert runtime_docker.project_inventory(client, "
            '"private-project") == ([], set())\n'
            "assert runtime_docker.project_inventories(client, "
            '["private-project"]) == {"private-project": ([], set())}\n'
            "for name in (\n"
            '    "search.operations.deployment.inference",\n'
            '    "search.operations.deployment.release",\n'
            '    "search.operations.deployment.gateway",\n'
            '    "search.operations.deployment.gateway.activation",\n'
            '    "search.operations.deployment.inference_runtime",\n'
            '    "search.operations.deployment.gpu",\n'
            '    "search.operations.models.preparation",\n'
            '    "torch", "fastapi", "django", "rest_framework", '
            '"adrf", "pydantic",\n'
            "):\n"
            "    assert not any(\n"
            '        loaded == name or loaded.startswith(name + ".") for '
            "loaded in sys.modules\n"
            "    ), name\n"
            "assert runtime_docker.MAX_COMMANDS == 64\n"
        )
        result = subprocess.run(
            [sys.executable, "-I", "-S", "-B", "-c", script, str(ROOT)],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        self.assertEqual(0, result.returncode, result.stderr)

    def test_default_runner_and_clock_use_the_shared_client_owners(self):
        result = subprocess.CompletedProcess([], 0, "ok", "")
        with (
            mock.patch.object(
                runtime_docker.time, "monotonic", side_effect=[10, 20, 30]
            ),
            mock.patch.object(image_build, "_run", return_value=result) as run,
        ):
            client = runtime_docker.Docker(Path("/private-client"), None)
            self.assertEqual(1810, client.deadline)
            self.assertEqual(b"ok", client.call(["info"]))
        run.assert_called_once_with(
            [
                "docker",
                "--host",
                "unix:///var/run/docker.sock",
                "--config",
                "/private-client",
                "info",
            ],
            timeout=30,
            environment={
                "PATH": "/usr/local/bin:/usr/bin:/bin",
                "LANG": "C.UTF-8",
                "LC_ALL": "C.UTF-8",
            },
        )

    def test_combined_streams_are_charged_to_the_shared_cumulative_limit(self):
        runner = mock.Mock(
            return_value=subprocess.CompletedProcess([], 0, b"ok", b"xx")
        )
        client = runtime_docker.Docker(Path("/private-client"), runner)
        with (
            mock.patch.object(image_build, "MAX_OUTPUT_BYTES", 4),
            mock.patch.object(image_build, "MAX_TOTAL_OUTPUT_BYTES", 6),
        ):
            self.assertEqual(b"ok", client.call(["info"]))
            with self.assertRaisesRegex(
                runtime_docker.InferenceError, "^inference_output_limit$"
            ):
                client.call(["info"])
        self.assertEqual(8, client.total_bytes)
        self.assertEqual(2, runner.call_count)

    def test_inspect_preserves_shared_parser_and_runtime_shape_error(self):
        runner = mock.Mock()
        client = runtime_docker.Docker(Path("/private-client"), runner)
        for raw, expected, code in (
            (
                b'{"Id":"sha256:first","Id":"sha256:second"}',
                image_build.ImageBuildError,
                "image_build_json_invalid",
            ),
            (
                b"[]",
                runtime_docker.InferenceError,
                "inference_image_inspection_invalid",
            ),
        ):
            with self.subTest(raw=raw):
                runner.return_value = subprocess.CompletedProcess(
                    [], 0, raw, b""
                )
                with self.assertRaisesRegex(expected, "^" + code + "$"):
                    client.inspect("private-reference")
                self.assertEqual(
                    [
                        "image",
                        "inspect",
                        "--format",
                        "{{json .}}",
                        "private-reference",
                    ],
                    runner.call_args.args[0][5:],
                )

    def test_result_precedence_keeps_failed_bytes_and_exact_boundaries(self):
        fixtures = (
            (
                "malformed-before-caps-time-and-exit",
                subprocess.CompletedProcess([], True, ["PRIVATE"], b"x"),
                3,
                90,
                101,
                "inference_command_invalid",
                3,
                1,
                1,
            ),
            (
                "combined-UTF8-cap-before-time-and-exit",
                subprocess.CompletedProcess([], 1, "測試", b"abc"),
                0,
                90,
                101,
                "inference_output_limit",
                9,
                1,
                1,
            ),
            (
                "cumulative-cap-before-time-and-exit",
                subprocess.CompletedProcess([], 1, b"a", b"b"),
                11,
                90,
                101,
                "inference_output_limit",
                13,
                1,
                1,
            ),
            (
                "late-before-nonzero-exit",
                subprocess.CompletedProcess([], 1, "測", b"e"),
                0,
                90,
                101,
                "inference_command_timeout",
                4,
                1,
                2,
            ),
            (
                "equal-caps-and-deadline-reach-nonzero-exit",
                subprocess.CompletedProcess([], 1, "測", b"12345"),
                4,
                90,
                100,
                "inference_command_failed",
                12,
                1,
                2,
            ),
            (
                "zero-remaining-before-malformed-result",
                subprocess.CompletedProcess([], True, ["PRIVATE"], b"x"),
                0,
                100,
                101,
                "inference_command_budget",
                0,
                0,
                1,
            ),
        )
        for (
            label,
            result,
            previous,
            started,
            finished,
            code,
            total,
            runs,
            clock_calls,
        ) in fixtures:
            with (
                self.subTest(case=label),
                mock.patch.object(image_build, "MAX_OUTPUT_BYTES", 8),
                mock.patch.object(image_build, "MAX_TOTAL_OUTPUT_BYTES", 12),
                mock.patch.object(
                    runtime_docker.time,
                    "monotonic",
                    side_effect=[started, finished],
                ) as clock,
            ):
                runner = mock.Mock(return_value=result)
                client = runtime_docker.Docker(
                    "/private-client", runner, deadline=100
                )
                client.total_bytes = previous
                with self.assertRaisesRegex(
                    runtime_docker.InferenceError, "^" + code + "$"
                ) as caught:
                    client.call(["info"], timeout=30)
                self.assertNotIn("PRIVATE", str(caught.exception))
                self.assertEqual(client.calls, 1)
                self.assertEqual(client.total_bytes, total)
                self.assertEqual(runner.call_count, runs)
                self.assertEqual(clock.call_count, clock_calls)
                if runs:
                    self.assertEqual(
                        runner.call_args.kwargs["timeout"], 100 - started
                    )

    def test_post_guard_refusal_precedes_malformed_result_admission(self):
        runner = mock.Mock(
            return_value=subprocess.CompletedProcess(
                [], True, ["PRIVATE"], b"PRIVATE"
            )
        )
        verify = mock.Mock(
            side_effect=[
                None,
                runtime_docker.InferenceError(
                    "inference_client_configuration_changed"
                ),
            ]
        )
        client = runtime_docker.Docker(
            "/private-client", runner, deadline=100, verify_client=verify
        )
        with mock.patch.object(
            runtime_docker.time, "monotonic", return_value=90
        ) as clock:
            with self.assertRaisesRegex(
                runtime_docker.InferenceError,
                "^inference_client_configuration_changed$",
            ) as caught:
                client.call(["info"])
        self.assertNotIn("PRIVATE", str(caught.exception))
        self.assertEqual(verify.call_count, 2)
        self.assertEqual(runner.call_count, 1)
        self.assertEqual(clock.call_count, 1)
        self.assertEqual(client.calls, 1)
        self.assertEqual(client.total_bytes, 0)


class ProjectInventoryTests(unittest.TestCase):
    @staticmethod
    def projection(values):
        return b"\n".join(json.dumps(value).encode() for value in values)

    def client(self, containers, networks, *, max_commands=64):
        runner = mock.Mock(
            side_effect=[
                subprocess.CompletedProcess([], 0, output, b"")
                for output in (containers, networks)
            ]
        )
        return (
            runtime_docker.Docker(
                "/private-client", runner, max_commands=max_commands
            ),
            runner,
        )

    def test_inventory_uses_only_filtered_read_commands_and_shared_budget(
        self,
    ):
        ids = [letter * 64 for letter in "abc"]
        names = ["private-project_first", "private-project_second"]
        networks = b"\n".join(
            json.dumps({"Name": name}).encode() for name in names
        )
        client, runner = self.client(
            ("\n".join(ids) + "\n").encode(), networks
        )
        self.assertEqual(
            runtime_docker.project_inventory(client, "private-project"),
            (ids, set(names)),
        )
        self.assertEqual(client.calls, 2)
        self.assertEqual(runner.call_count, 2)
        self.assertEqual(
            [call.args[0][5:] for call in runner.call_args_list],
            [
                [
                    "ps",
                    "--all",
                    "--quiet",
                    "--no-trunc",
                    "--filter",
                    "label=com.docker.compose.project=private-project",
                ],
                [
                    "network",
                    "ls",
                    "--no-trunc",
                    "--format",
                    "{{json .}}",
                    "--filter",
                    "name=private-project_",
                ],
            ],
        )

    def test_invalid_container_inventory_stops_before_network_query(self):
        cases = [
            b"\xff",
            b"short\n",
            b"A" * 64,
            b" " + b"a" * 64,
            (b"a" * 64 + b"\n") * 2,
            "\n".join(letter * 64 for letter in "abcd").encode(),
        ]
        for raw in cases:
            with self.subTest(raw=raw):
                client, runner = self.client(raw, b"")
                with self.assertRaisesRegex(
                    runtime_docker.InferenceError,
                    "^inference_container_inventory_invalid$",
                ):
                    runtime_docker.project_inventory(client, "private-project")
                self.assertEqual(runner.call_count, 1)

    def test_invalid_network_inventory_has_a_closed_diagnostic(self):
        cases = [
            [None],
            [[]],
            [{}],
            [{"Name": 1}],
            [{"Name": []}],
            [{"Name": {}}],
            [{"Name": "same"}, {"Name": "same"}],
            [{"Name": name} for name in ("first", "second", "third")],
        ]
        for values in cases:
            with self.subTest(values=values):
                raw = b"\n".join(
                    json.dumps(value).encode() for value in values
                )
                client, runner = self.client(b"", raw)
                with self.assertRaisesRegex(
                    runtime_docker.InferenceError,
                    "^inference_network_inventory_invalid$",
                ):
                    runtime_docker.project_inventory(client, "private-project")
                self.assertEqual(runner.call_count, 2)

    def test_duplicate_json_keys_still_use_the_strict_shared_parser(self):
        client, _ = self.client(b"", b'{"Name":"first","Name":"second"}')
        with self.assertRaisesRegex(
            image_build.ImageBuildError, "^image_build_json_invalid$"
        ):
            runtime_docker.project_inventory(client, "private-project")

    def test_exhausted_budget_prevents_network_process_creation(self):
        client, runner = self.client(b"", b"", max_commands=1)
        with self.assertRaisesRegex(
            runtime_docker.InferenceError, "^inference_command_budget$"
        ):
            runtime_docker.project_inventory(client, "private-project")
        self.assertEqual(client.calls, 2)
        self.assertEqual(runner.call_count, 1)

    def test_bulk_inventory_projects_only_ids_and_projects_in_two_commands(
        self,
    ):
        identifiers = [letter * 64 for letter in "abcdef"]
        containers = [
            {"Id": identifier, "Project": project}
            for project, members in (
                ("first", identifiers[:3]),
                ("second", identifiers[3:]),
                ("foreign", ["9" * 64]),
            )
            for identifier in members
        ]
        networks = [
            {"Name": name}
            for name in ("first_backend", "second_backend", "foreign_backend")
        ]
        client, runner = self.client(
            self.projection(containers), self.projection(networks)
        )
        self.assertEqual(
            runtime_docker.project_inventories(client, ["first", "second"]),
            {
                "first": (identifiers[:3], {"first_backend"}),
                "second": (identifiers[3:], {"second_backend"}),
            },
        )
        self.assertEqual(client.calls, 2)
        self.assertEqual(
            [call.args[0][5:] for call in runner.call_args_list],
            [
                [
                    "ps",
                    "--all",
                    "--no-trunc",
                    "--filter",
                    "label=com.docker.compose.project",
                    "--format",
                    '{"Id":{{json .ID}},"Project":{{json '
                    '(.Label "com.docker.compose.project")}}}',
                ],
                [
                    "network",
                    "ls",
                    "--no-trunc",
                    "--format",
                    '{"Name":{{json .Name}}}',
                ],
            ],
        )

    def test_bulk_inventory_keeps_empty_projects_and_substring_networks(self):
        client, _ = self.client(
            b"",
            self.projection(
                [{"Name": "project_backend"}, {"Name": "xproject_rogue"}]
            ),
        )
        self.assertEqual(
            runtime_docker.project_inventories(client, ("project", "empty")),
            {
                "project": ([], {"project_backend", "xproject_rogue"}),
                "empty": ([], set()),
            },
        )
        client, _ = self.client(b"", b"")
        self.assertEqual(
            runtime_docker.project_inventories(
                client, ["p" * 128, "space name"]
            ),
            {"p" * 128: ([], set()), "space name": ([], set())},
        )

    def test_bulk_invalid_project_names_never_consume_a_command(self):
        for projects in (
            None,
            {},
            [],
            (),
            "project",
            [""],
            ["project", "project"],
            ["project", True],
            ["p" * 129],
            ["氣候"],
            ["line\nfeed"],
            ["carriage\rreturn"],
            ["tab\tname"],
            ["nul\x00name"],
            ["del\x7fname"],
        ):
            with self.subTest(projects=projects):
                client, runner = self.client(b"", b"")
                with self.assertRaises(runtime_docker.InferenceError):
                    runtime_docker.project_inventories(client, projects)
                runner.assert_not_called()
                self.assertEqual(client.calls, 0)

    def test_bulk_container_projection_is_strict_even_for_foreign_projects(
        self,
    ):
        row = {"Id": "a" * 64, "Project": "project"}
        cases = [
            [None],
            [[]],
            [{}],
            [{"Id": row["Id"]}],
            [{"Project": "project"}],
            [row | {"Id": 1}],
            [row | {"Id": "short"}],
            [row | {"Id": "A" * 64}],
            [row | {"Project": None}],
            [row | {"Project": ""}],
            [row | {"Project": True}],
            [row | {"Project": []}],
            [row | {"Env": ["PRIVATE_SENTINEL"]}],
            [row, row],
            [row, row | {"Project": "foreign"}],
            [row | {"Id": "short", "Project": "foreign"}],
            [row | {"Id": letter * 64} for letter in "abcd"],
        ]
        for values in cases:
            with self.subTest(values=values):
                client, runner = self.client(self.projection(values), b"")
                with self.assertRaisesRegex(
                    runtime_docker.InferenceError,
                    "^inference_container_inventory_invalid$",
                ) as caught:
                    runtime_docker.project_inventories(client, ["project"])
                self.assertEqual(runner.call_count, 1)
                self.assertNotIn("PRIVATE_SENTINEL", str(caught.exception))

    def test_bulk_network_projection_is_strict_and_bounded(self):
        cases = [
            [None],
            [[]],
            [{}],
            [{"Name": None}],
            [{"Name": []}],
            [{"Name": ""}],
            [{"Name": "foreign", "Env": ["PRIVATE_SENTINEL"]}],
            [{"Name": "foreign"}, {"Name": "foreign"}],
            [{"Name": "project_" + name} for name in ("one", "two", "three")],
        ]
        for values in cases:
            with self.subTest(values=values):
                client, runner = self.client(b"", self.projection(values))
                with self.assertRaisesRegex(
                    runtime_docker.InferenceError,
                    "^inference_network_inventory_invalid$",
                ) as caught:
                    runtime_docker.project_inventories(client, ["project"])
                self.assertEqual(runner.call_count, 2)
                self.assertNotIn("PRIVATE_SENTINEL", str(caught.exception))

    def test_bulk_rows_use_the_shared_strict_json_parser(self):
        for containers, networks, code in (
            (b"\xff", b"", "inference_container_inventory_invalid"),
            (
                b'{"Id":"first","Id":"second","Project":"project"}',
                b"",
                "inference_container_inventory_invalid",
            ),
            (
                b"",
                b'{"Name":"first","Name":"second"}',
                "inference_network_inventory_invalid",
            ),
            (b"", b"\xff", "inference_network_inventory_invalid"),
        ):
            with self.subTest(containers=containers, networks=networks):
                client, _ = self.client(containers, networks)
                with (
                    mock.patch.object(
                        image_build, "_json", wraps=image_build._json
                    ) as parser,
                    self.assertRaisesRegex(
                        runtime_docker.InferenceError, "^" + code + "$"
                    ),
                ):
                    runtime_docker.project_inventories(client, ["project"])
                parser.assert_called_once_with(containers or networks)

    def test_bulk_reads_charge_both_existing_command_budget_boundaries(self):
        for limit in (64, 128):
            with self.subTest(limit=limit):
                client, runner = self.client(b"", b"", max_commands=limit)
                client.calls = limit - 1
                with self.assertRaisesRegex(
                    runtime_docker.InferenceError,
                    "^inference_command_budget$",
                ):
                    runtime_docker.project_inventories(client, ["project"])
                self.assertEqual(client.calls, limit + 1)
                self.assertEqual(runner.call_count, 1)
        self.assertEqual(runtime_docker.MAX_COMMANDS, 64)

    def test_bulk_foreign_metadata_still_consumes_existing_output_limits(
        self,
    ):
        containers = self.projection([{"Id": "a" * 64, "Project": "foreign"}])
        networks = self.projection([{"Name": "foreign_backend"}])
        for per_call, cumulative, calls in (
            (len(containers) - 1, 1024, 1),
            (1024, len(containers) + len(networks) - 1, 2),
        ):
            with (
                self.subTest(per_call=per_call, cumulative=cumulative),
                mock.patch.object(image_build, "MAX_OUTPUT_BYTES", per_call),
                mock.patch.object(
                    image_build, "MAX_TOTAL_OUTPUT_BYTES", cumulative
                ),
            ):
                client, runner = self.client(containers, networks)
                with self.assertRaisesRegex(
                    runtime_docker.InferenceError,
                    "^inference_output_limit$",
                ):
                    runtime_docker.project_inventories(client, ["project"])
                self.assertEqual(runner.call_count, calls)

    def test_bulk_deadline_stops_the_second_process(self):
        client, runner = self.client(b"", b"")
        client.deadline = 1
        with (
            mock.patch.object(
                runtime_docker.time, "monotonic", side_effect=[0, 0, 2]
            ),
            self.assertRaisesRegex(
                runtime_docker.InferenceError, "^inference_command_budget$"
            ),
        ):
            runtime_docker.project_inventories(client, ["project"])
        self.assertEqual(runner.call_count, 1)

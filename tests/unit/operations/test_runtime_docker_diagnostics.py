"""Docker client failures retain fixed diagnostics without exposing output."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from search.operations.deployment import runtime_docker
from search.operations.deployment.images import build as image_build

pytestmark = pytest.mark.unit

PRIVATE = "private-docker-output-credential-must-never-be-printed"


class RuntimeDockerDiagnosticTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(
            prefix="depositar-docker-diagnostic-"
        )
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def assert_client_failure(self, action, expected):
        with self.assertRaises(runtime_docker.InferenceError) as result:
            action()
        self.assertEqual((expected,), result.exception.args)
        self.assertNotIn(PRIVATE, str(result.exception))

    def client(self, *, outputs=None, **options):
        if outputs is None:
            outputs = [subprocess.CompletedProcess([], 0, b"", b"")]
        runner = Mock(side_effect=outputs)
        return runtime_docker.Docker(
            self.root / PRIVATE, runner, **options
        ), runner

    def test_invalid_client_configuration_is_a_fixed_diagnostic(self):
        for options, expected in (
            ({"max_commands": True}, "inference_command_budget_invalid"),
            ({"max_commands": 0}, "inference_command_budget_invalid"),
            ({"verify_client": PRIVATE}, "inference_client_guard_invalid"),
        ):
            with self.subTest(options=options):
                runner = Mock(
                    side_effect=AssertionError("runner must not execute")
                )
                self.assert_client_failure(
                    lambda: runtime_docker.Docker(
                        self.root / PRIVATE, runner, **options
                    ),
                    expected,
                )
                runner.assert_not_called()

    def test_exhausted_command_count_does_not_retry_the_runner(self):
        client, runner = self.client(max_commands=1)

        def exhaust():
            self.assertEqual(client.call(["info"]), b"")
            client.call(["info"])

        self.assert_client_failure(exhaust, "inference_command_budget")
        self.assertEqual(runner.call_count, 1)

    def test_expired_total_budget_stops_before_a_command(self):
        client, runner = self.client(deadline=0)
        with patch.object(runtime_docker.time, "monotonic", return_value=1):
            self.assert_client_failure(
                lambda: client.call(["info"]), "inference_command_budget"
            )
        runner.assert_not_called()

    def test_command_finishing_after_deadline_has_a_fixed_timeout(self):
        client, runner = self.client(deadline=100)
        with patch.object(
            runtime_docker.time, "monotonic", side_effect=[0, 101]
        ):
            self.assert_client_failure(
                lambda: client.call(["info"]), "inference_command_timeout"
            )
        self.assertEqual(runner.call_count, 1)

    def test_raw_output_and_cumulative_output_limits_do_not_print_bytes(self):
        for cumulative in (False, True):
            with self.subTest(cumulative=cumulative):
                outputs = [
                    subprocess.CompletedProcess([], 0, PRIVATE.encode(), b"")
                ]
                if cumulative:
                    outputs *= 2
                client, runner = self.client(outputs=outputs)

                def overflow():
                    if cumulative:
                        self.assertEqual(
                            client.call(["info"]), PRIVATE.encode()
                        )
                    client.call(["info"])

                with (
                    patch.object(
                        image_build,
                        "MAX_OUTPUT_BYTES",
                        len(PRIVATE) if cumulative else len(PRIVATE) - 1,
                    ),
                    patch.object(
                        image_build, "MAX_TOTAL_OUTPUT_BYTES", len(PRIVATE)
                    ),
                ):
                    self.assert_client_failure(
                        overflow, "inference_output_limit"
                    )
                self.assertEqual(runner.call_count, 2 if cumulative else 1)

    def test_invalid_runner_result_does_not_print_its_stream_values(self):
        for result in (
            subprocess.CompletedProcess([], True, PRIVATE, PRIVATE),
            subprocess.CompletedProcess([], 0, [PRIVATE], b""),
            subprocess.CompletedProcess([], 0, b"", {PRIVATE: PRIVATE}),
        ):
            with self.subTest(result_type=type(result.stdout).__name__):
                client, runner = self.client(outputs=[result])
                self.assert_client_failure(
                    lambda: client.call(["info"]), "inference_command_invalid"
                )
                self.assertEqual(runner.call_count, 1)

    def test_failed_commands_keep_process_details_private(self):
        for result in (
            subprocess.CompletedProcess([], 1, PRIVATE, PRIVATE),
            OSError(PRIVATE),
            subprocess.TimeoutExpired(
                PRIVATE, 30, output=PRIVATE, stderr=PRIVATE
            ),
        ):
            with self.subTest(result_type=type(result).__name__):
                client, runner = self.client(outputs=[result])
                self.assert_client_failure(
                    lambda: client.call(["info"]),
                    "inference_command_timeout"
                    if isinstance(result, subprocess.TimeoutExpired)
                    else "inference_command_failed",
                )
                self.assertEqual(runner.call_count, 1)

    def test_non_object_image_report_has_a_fixed_diagnostic(self):
        client, runner = self.client(
            outputs=[subprocess.CompletedProcess([], 0, b"[]", PRIVATE)]
        )
        self.assert_client_failure(
            lambda: client.inspect(PRIVATE),
            "inference_image_inspection_invalid",
        )
        self.assertEqual(runner.call_count, 1)

    def test_container_inventory_fails_before_querying_networks(self):
        client, runner = self.client(
            outputs=[subprocess.CompletedProcess([], 0, PRIVATE, b"")]
        )
        self.assert_client_failure(
            lambda: runtime_docker.project_inventory(client, PRIVATE),
            "inference_container_inventory_invalid",
        )
        self.assertEqual(runner.call_count, 1)

    def test_network_inventory_has_a_fixed_diagnostic(self):
        client, runner = self.client(
            outputs=[
                subprocess.CompletedProcess([], 0, b"", PRIVATE),
                subprocess.CompletedProcess([], 0, b'{"Name":123}', PRIVATE),
            ]
        )
        self.assert_client_failure(
            lambda: runtime_docker.project_inventory(client, PRIVATE),
            "inference_network_inventory_invalid",
        )
        self.assertEqual(runner.call_count, 2)

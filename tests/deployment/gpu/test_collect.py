"""Test bounded process and metadata helpers used by integration fixtures."""

import sys
import tempfile
import unittest
from functools import partial
from pathlib import Path
from unittest import mock

import pytest

from search.operations.deployment.gpu import collect as gpu_collect
from search.operations.deployment.gpu import contract as gpu_contract
from search.operations.shared.paths import repository_root

pytestmark = pytest.mark.integration


class MetadataCollectionTests(unittest.TestCase):
    def test_no_names_labels_env_commands_or_health_logs_in_projection(self):
        for excluded in (
            ".Name",
            ".Config.Labels",
            "json .Config.Env",
            ".Config.Cmd",
            ".State.Health",
            "json .Options",
        ):
            self.assertNotIn(excluded, gpu_collect.INSPECT_FORMAT)
        self.assertIn("NVIDIA_VISIBLE_DEVICES", gpu_collect.INSPECT_FORMAT)
        self.assertIn(
            'index .HostConfig "Annotations"', gpu_collect.INSPECT_FORMAT
        )
        self.assertIn('index .HostConfig "Mounts"', gpu_collect.INSPECT_FORMAT)

    def test_actual_mount_probe_reads_metadata_only(self):
        def measured_runner(argv, **limits):
            coverage = sys.modules.get("coverage")
            active = coverage.Coverage.current() if coverage else None
            if active is not None:
                site = Path(coverage.__file__).resolve().parents[1]
                entry = repository_root() / "tests/support"
                argv = [
                    sys.executable,
                    *argv[1:4],
                    str(entry / "isolated_coverage.py"),
                    str(site),
                    active.config.data_file,
                    *argv[4:],
                ]
            return gpu_collect.bounded_runner(argv, **limits)

        probe = partial(gpu_collect.probe_bind_source, runner=measured_runner)
        with tempfile.TemporaryDirectory(
            prefix="depositar-gpu-source."
        ) as directory:
            source = Path(directory)
            file = source / "private"
            file.write_text("SECRET_DO_NOT_READ")
            probe(str(file))
            probe(str(source))
            link = source / "alias"
            link.symlink_to(file)
            with self.assertRaisesRegex(
                gpu_contract.GPUOwnershipError,
                "^gpu_ownership_mount_source_alias$",
            ):
                probe(str(link))
            with self.assertRaisesRegex(
                gpu_contract.GPUOwnershipError,
                "^gpu_ownership_mount_source_unverified$",
            ):
                probe(str(source / "missing"))

    def test_real_bounded_runner_output_and_timeout(self):
        result = gpu_collect.bounded_runner(
            [sys.executable, "-I", "-S", "-c", "print('ok')"],
            timeout=2,
            max_bytes=128,
        )
        self.assertEqual(result.stdout, "ok\n")
        with self.assertRaisesRegex(
            gpu_contract.GPUOwnershipError,
            "^gpu_ownership_command_output_limit$",
        ):
            gpu_collect.bounded_runner(
                [sys.executable, "-I", "-S", "-c", "print('x'*1024)"],
                timeout=2,
                max_bytes=128,
            )
        with self.assertRaisesRegex(
            gpu_contract.GPUOwnershipError, "^gpu_ownership_command_timeout$"
        ):
            gpu_collect.bounded_runner(
                [
                    sys.executable,
                    "-I",
                    "-S",
                    "-c",
                    "import time;time.sleep(1)",
                ],
                timeout=0.02,
                max_bytes=128,
            )

    def test_failed_stream_preserves_all_cleanup_and_order(self):
        events = []
        stdout, stderr = mock.Mock(), mock.Mock()
        stdout.fileno.return_value = 11
        stderr.fileno.return_value = 12
        stdout.close.side_effect = lambda: events.append("stdout.close")
        stderr.close.side_effect = lambda: events.append("stderr.close")
        process = mock.Mock(pid=123, stdout=stdout, stderr=stderr)
        process.wait.side_effect = lambda **_limits: events.append("wait")
        selector = mock.Mock()
        selector.get_map.return_value = {11: stdout, 12: stderr}
        selector.select.return_value = [
            (mock.Mock(fileobj=stdout, data="stdout"), 1)
        ]
        selector.close.side_effect = lambda: events.append("selector.close")

        with (
            mock.patch.object(
                gpu_collect.subprocess, "Popen", return_value=process
            ),
            mock.patch.object(
                gpu_collect.selectors,
                "DefaultSelector",
                return_value=selector,
            ),
            mock.patch.object(gpu_collect.os, "set_blocking"),
            mock.patch.object(
                gpu_collect.os, "read", side_effect=OSError("SECRET_READ")
            ),
            mock.patch.object(gpu_collect.time, "monotonic", return_value=0),
            mock.patch.object(
                gpu_collect.os,
                "killpg",
                side_effect=lambda *_args: events.append("killpg"),
            ) as killpg,
        ):
            with self.assertRaisesRegex(
                gpu_contract.GPUOwnershipError,
                "^gpu_ownership_command_failed$",
            ):
                gpu_collect.bounded_runner(
                    ["fixture-command"], timeout=1, max_bytes=128
                )

        self.assertEqual(
            [
                "selector.close",
                "killpg",
                "wait",
                "stdout.close",
                "stderr.close",
            ],
            events,
        )
        killpg.assert_called_once_with(123, gpu_collect.signal.SIGKILL)
        process.wait.assert_called_once_with(timeout=2)
        stdout.close.assert_called_once_with()
        stderr.close.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()

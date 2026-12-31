"""Exercise CI retry policy without a registry or Docker daemon."""

import io
import json
import os
import select
import signal
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout, suppress
from pathlib import Path
from unittest.mock import Mock, call, patch

from depositarai.operations.shared.paths import repository_root
from scripts.ci.images import registry

IMAGE = "registry.example.test/python@sha256:" + "a" * 64


class RegistryTests(unittest.TestCase):
    def setUp(self):
        contexts = ExitStack()
        self.addCleanup(contexts.close)
        self.now = 0
        contexts.enter_context(
            patch.object(
                registry.time, "monotonic", side_effect=lambda: self.now
            )
        )
        self.docker_run = contexts.enter_context(
            patch.object(registry, "_docker")
        )
        self.sleep = contexts.enter_context(
            patch.object(registry.time, "sleep", side_effect=self.advance)
        )
        self.stderr = contexts.enter_context(redirect_stderr(io.StringIO()))
        self.stdout = contexts.enter_context(redirect_stdout(io.StringIO()))

    def advance(self, seconds):
        self.now += seconds

    def assert_attempts(self, count, delays):
        self.assertEqual(self.docker_run.call_count, count + 1)
        inspect, *attempts = self.docker_run.call_args_list
        self.assertEqual(
            inspect.args[0], ["docker", "image", "inspect", IMAGE]
        )
        for attempt in attempts:
            self.assertEqual(attempt.args[0], ["docker", "pull", IMAGE])
            self.assertIs(attempt.args[1], inspect.args[1])
        self.assertEqual(self.sleep.call_args_list, [call(d) for d in delays])

    def test_local_digest_is_used_without_a_pull(self):
        self.docker_run.return_value = (0, "")
        self.assertEqual(registry.pull_images([IMAGE]), 0)
        self.assert_attempts(0, [])

    def test_rate_limit_server_error_and_disconnect_retry_same_digest(self):
        self.docker_run.side_effect = [
            (1, ""),
            (1, "toomanyrequests: Rate exceeded\n"),
            (1, "received unexpected HTTP status: 503\n"),
            (1, "read tcp: connection reset by peer\n"),
            (0, ""),
        ]
        self.assertEqual(registry.pull_images([IMAGE]), 0)
        self.assert_attempts(4, [5, 15, 45])
        self.assertIn("Rate exceeded", self.stderr.getvalue())
        self.assertIn(f"Pulling CI image {IMAGE}", self.stdout.getvalue())

    def test_push_retries_the_same_tag(self):
        self.docker_run.side_effect = [
            (1, "received unexpected HTTP status: 503\n"),
            (1, "unknown blob\n"),
            (
                1,
                "errors:\nmanifest blob unknown: blob unknown to registry\n",
            ),
            (0, ""),
        ]
        self.assertEqual(registry.push_image(IMAGE, timeout=90), 0)
        self.assertEqual(
            [attempt.args[0] for attempt in self.docker_run.call_args_list],
            [["docker", "push", IMAGE]] * 4,
        )

    def test_exhaustion_preserves_final_exit_status(self):
        self.docker_run.side_effect = [(1, "")] + [
            (status, "HTTP/1.1 429\n") for status in (1, 2, 3, 27)
        ]
        self.assertEqual(registry.pull_images([IMAGE, "unused"]), 27)
        self.assert_attempts(4, [5, 15, 45])

    def test_proxy_error_can_report_only_the_status_and_reason(self):
        self.docker_run.side_effect = [
            (1, ""),
            (1, "unknown: 502 Bad Gateway\n"),
            (0, ""),
        ]
        self.assertEqual(registry.pull_images([IMAGE]), 0)
        self.assert_attempts(2, [5])

    def test_client_header_timeout_retries_same_digest(self):
        self.docker_run.side_effect = [
            (1, ""),
            (
                1,
                "Error response from daemon: net/http: request canceled "
                "while waiting for connection "
                "(Client.Timeout exceeded while awaiting headers)\n",
            ),
            (0, ""),
        ]
        self.assertEqual(registry.pull_images([IMAGE]), 0)
        self.assert_attempts(2, [5])

    def test_nontransient_errors_return_immediately(self):
        for error in (
            "digest mismatch\nunexpected HTTP status: 503\n",
            "unauthorized\nClient.Timeout exceeded while awaiting headers\n",
            "filesystem layer verification failed for digest sha256:abcd\n",
            "manifest unknown\nconnection reset by peer\n",
            "manifest for image not found: manifest unknown\n",
            "pull access denied; denied: requested access is denied\n",
            "failed to connect to the Docker API: connection refused\n",
            "Client.Timeout exceeded while reading the response body\n",
            "write /var/lib/docker: no space left on device\n",
        ):
            with self.subTest(error=error):
                self.docker_run.reset_mock()
                self.docker_run.side_effect = [(1, ""), (19, error)]
                self.assertEqual(registry.pull_images([IMAGE]), 19)
                self.assert_attempts(1, [])
                self.assertIn(error, self.stderr.getvalue())

    def test_inspect_pulls_and_backoff_share_the_pull_deadline(self):
        remaining = []

        def docker(command, budget, **_options):
            remaining.append(budget.remaining())
            if command[1] == "image":
                self.advance(70)
                return 1, ""
            self.advance(50)
            return 1, "received unexpected HTTP status: 503"

        self.docker_run.side_effect = docker
        self.assertEqual(registry.pull_images([IMAGE]), 124)
        self.assertEqual(remaining, [180, 110, 55])
        self.assert_attempts(2, [5, 5])
        self.assertTrue(
            self.stderr.getvalue().endswith(registry.TIMEOUT_ERROR + "\n")
        )

    def test_image_batch_does_not_restart_the_deadline(self):
        remaining = []

        def docker(_command, budget, **_options):
            remaining.append(budget.remaining())
            self.advance(80)
            return 0, ""

        self.docker_run.side_effect = docker
        self.assertEqual(registry.pull_images([IMAGE, IMAGE, IMAGE]), 0)
        self.assertEqual(remaining, [180, 100, 20])

    def test_build_retry_shares_the_build_deadline(self):
        remaining = []

        def docker(_command, budget):
            available = budget.remaining()
            remaining.append(available)
            self.advance(min(590, available))
            return (
                1,
                "ERROR: failed to solve: failed to resolve source metadata: "
                "HTTP 503",
            )

        self.docker_run.side_effect = docker
        self.assertEqual(registry.bake_target("web", []), 124)
        self.assertEqual(remaining, [600, 5])
        self.assertEqual(self.now, 600)
        self.assertTrue(
            self.stderr.getvalue().endswith(registry.TIMEOUT_ERROR + "\n")
        )

    def test_only_the_final_registry_diagnostic_can_retry_a_build(self):
        for output, retries in (
            (
                "ERROR: failed to build: failed to solve: failed to resolve "
                "source metadata: unexpected status from HEAD request to "
                "https://registry.example.test/manifests/image: "
                "502 Bad Gateway\n",
                True,
            ),
            (
                "ERROR: failed to solve: failed to copy local files: "
                "unexpected EOF\n",
                False,
            ),
            (
                "#8 0.10 npm ERR! registry returned HTTP 503\n"
                "ERROR: failed to solve: process did not complete "
                "successfully: exit code: 1\n",
                False,
            ),
        ):
            with self.subTest(output=output):
                started = self.now
                self.docker_run.reset_mock()
                self.stderr.seek(0)
                self.stderr.truncate()
                self.docker_run.side_effect = [(1, output), (0, "")]
                self.assertEqual(
                    registry.bake_target("web", []), 0 if retries else 1
                )
                self.assertEqual(self.now - started, 5 if retries else 0)
                self.assertEqual(
                    self.docker_run.call_count, 2 if retries else 1
                )
                self.assertTrue(self.stderr.getvalue().startswith(output))


class BuiltImageTests(unittest.TestCase):
    def built(self, record):
        with tempfile.TemporaryDirectory() as directory:
            metadata = Path(directory) / "metadata.json"
            metadata.write_text(json.dumps({"web": record}))
            return registry.built_image(metadata, "web")

    def test_the_config_id_wins_over_the_index_digest(self):
        config, index = "sha256:" + "c" * 64, "sha256:" + "d" * 64
        record = {"containerimage.digest": index}
        self.assertEqual(self.built(record), index)
        record["containerimage.config.digest"] = config
        self.assertEqual(self.built(record), config)

    def test_a_missing_or_malformed_id_fails(self):
        for record in (
            {},
            {"containerimage.digest": "sha256:abc"},
            {"containerimage.config.digest": "registry.invalid/web:tag"},
        ):
            with (
                self.subTest(record=record),
                self.assertRaisesRegex(ValueError, "^web: expected a built"),
            ):
                self.built(record)


class RegistryCommandDeadlineTests(unittest.TestCase):
    def test_stalled_inspect_and_build_return_the_fixed_timeout(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            docker = root / "docker"
            docker.write_text(
                f"#!{sys.executable} -S\n"
                "import signal, sys\n"
                "print(sys.argv[1], file=sys.stderr, flush=True)\n"
                "signal.pause()\n"
            )
            docker.chmod(0o700)
            collect = registry._collect
            spawn = subprocess.Popen

            def capture_command(*args, **options):
                options["stderr"] = subprocess.PIPE
                return spawn(*args, **options)

            def collect_started_command(process, budget):
                self.assertEqual(process.stderr.readline(), command + "\n")
                clock.monotonic.return_value = budget.deadline
                return collect(process, budget)

            for operation, command in (
                (lambda: registry.pull_images([IMAGE]), "image"),
                (lambda: registry.bake_target("web", []), "buildx"),
            ):
                clock = Mock()
                clock.monotonic.return_value = 0
                with (
                    self.subTest(command=command),
                    patch.dict(os.environ, {"PATH": temporary}),
                    patch.object(registry, "time", clock),
                    patch.object(subprocess, "Popen", capture_command),
                    patch.object(
                        registry, "_collect", collect_started_command
                    ),
                    redirect_stderr(io.StringIO()) as stderr,
                ):
                    self.assertEqual(operation(), 124)
                    self.assertEqual(
                        stderr.getvalue(), registry.TIMEOUT_ERROR + "\n"
                    )


class RegistryBuildCancellationTests(unittest.TestCase):
    def test_signals_stop_the_foreground_build_group(self):
        with tempfile.TemporaryDirectory() as temporary:
            docker = Path(temporary) / "docker"
            docker.write_text(
                f"#!{sys.executable}\n"
                + (
                    repository_root()
                    / "tests/deployment/fixtures"
                    / "registry_build_process_group.py"
                ).read_text(encoding="utf-8"),
            )
            docker.chmod(0o700)
            for signum in (signal.SIGTERM, signal.SIGINT):
                with self.subTest(signum=signum):
                    self.assert_build_stops(temporary, signum)

    def assert_build_stops(self, docker_path, signum):
        with subprocess.Popen(
            [sys.executable, "-S", "-B", registry.__file__, "bake", "web"],
            env={**os.environ, "PATH": docker_path},
            stdout=subprocess.PIPE,
            start_new_session=True,
        ) as supervisor:
            build_group = None
            try:
                output = supervisor.stdout
                self.assertTrue(select.select([output], [], [], 5)[0])
                build_group = int(output.readline())
                supervisor.send_signal(signum)
                status = supervisor.wait(timeout=5)
                # Docker and its child both inherit this pipe.
                self.assertTrue(
                    select.select([output], [], [], 5)[0],
                    "Docker build group survived cancellation",
                )
                self.assertEqual(output.read(1), b"")
                self.assertEqual(status, 128 + signum)
            finally:
                if build_group is not None:
                    with suppress(ProcessLookupError):
                        os.killpg(build_group, signal.SIGKILL)
                supervisor.kill()

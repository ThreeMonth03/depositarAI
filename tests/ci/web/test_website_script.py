"""Run test-search-web.sh with fake clients and real child groups."""

import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from depositarai.operations import dockerfile
from depositarai.operations.shared.paths import repository_root

ROOT = repository_root()
# Allow for coverage and for many other processes on the same machine.
WEB_SCRIPT_TIMEOUT = 90
WEB_MARKER_TIMEOUT = WEB_SCRIPT_TIMEOUT // 3
FIXTURE = "website-fixture"
COMMON = "entry-policy-common"
BROWSER = "website-nginx"
# This job pulls the browser image while it prepares its other images.
POLICY = "entry-policy"
PUBLIC_ENTRY_JOBS = (
    POLICY,
    "entry-policy-native",
    "entry-policy-runtime",
    "entry-gateway",
    "entry-gateway-identity-and-updates",
)
WEB_NPM_INSTALL = ["bash", "/install-npm.sh", "/web", "--prefer-offline"]
NODE_IMAGE = "mirror.gcr.io/library/" + dockerfile.base(
    "deploy/docker/web-nginx/Dockerfile", "node-base"
)
PYTHON_BASE = dockerfile.base("deploy/docker/api/Dockerfile", "python-base")
PYTHON_CONTEXT = (
    PYTHON_BASE
    + "=docker-image://mirror.gcr.io/library/python@"
    + PYTHON_BASE.rsplit("@", 1)[1]
)


def process_running(marker):
    process = Path("/proc") / marker.read_text() / "stat"
    deadline = time.monotonic() + 1
    while True:
        try:
            running = process.read_text().split(")", 1)[1].split()[0] != "Z"
        except (FileNotFoundError, ProcessLookupError):
            return False
        if not running or time.monotonic() >= deadline:
            return running
        time.sleep(0.01)


def phases(result, status=0):
    return re.findall(
        rf"(?m)^CI_PHASE phase=([a-z-]+) seconds=\d+ exit={status}$",
        result.stdout,
    )


def docker_calls(calls, *prefix):
    return [
        args
        for kind, args in calls
        if kind == "docker" and args[: len(prefix)] == [*prefix]
    ]


def pytest_calls(calls):
    return [
        args
        for kind, args in calls
        if kind == "python" and args[:3] == ["-B", "-m", "pytest"]
    ]


def test_partial_fixture_still_removes_its_network(tmp_path):
    docker = tmp_path / "docker"
    docker.write_text('#!/bin/sh\necho "$1" >> calls\ntest "$1" != rm\n')
    docker.chmod(0o700)
    script = ROOT / "scripts/ci/web/web-browser.sh"
    result = subprocess.run(
        [
            "bash",
            "-ec",
            'source "$1"; remove_browser_containers fixture; exit "$status"',
            "bash",
            script,
        ],
        cwd=tmp_path,
        env={
            **os.environ,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "browser_fixture_started": "1",
            "status": "19",
        },
        check=False,
    )
    assert result.returncode == 19
    assert (tmp_path / "calls").read_text().splitlines() == ["rm", "network"]


class WebsiteScriptTests(unittest.TestCase):
    def run_job(self, job, mode="cold", *, arguments=None, environment=None):
        """Return the result and commands; no background pull may survive."""
        with tempfile.TemporaryDirectory(prefix="depositar-web-pull-") as raw:
            temporary = Path(raw)
            log = temporary / "calls.jsonl"
            for command in ("docker", "python3"):
                executable = temporary / command
                module = f"website_ci_{command.removesuffix('3')}"
                executable.write_text(
                    f"#!{sys.executable}\n"
                    "import os, runpy, sys\n"
                    "sys.path.insert(0, os.getcwd())\n"
                    f"runpy.run_module('tests.support.{module}', "
                    "run_name='__main__')\n",
                    encoding="utf-8",
                )
                executable.chmod(0o700)
            client_environment = {
                "CI_NPM_CACHE": str(temporary / "npm"),
                **os.environ,
                **(environment or {}),
            }
            # The outer run sets these, and they change how pytest starts.
            for name in ("CI_ENV", "CI_WORKER_BUDGET", "COVERAGE_FILE"):
                client_environment.pop(name, None)
            client_environment.update(
                PATH=f"{temporary}{os.pathsep}{os.environ['PATH']}",
                XDG_CACHE_HOME=str(temporary / "cache"),
                DEPOSITAR_WEB_CI_TEST_ROOT=str(temporary),
                DEPOSITAR_WEB_CI_TEST_MODE=mode,
                DEPOSITAR_WEB_CI_TEST_JOB=job,
                DEPOSITAR_WEB_CI_TEST_TIMEOUT=str(WEB_MARKER_TIMEOUT),
                PYTHONDONTWRITEBYTECODE="1",
            )
            result = subprocess.run(
                [
                    "bash",
                    "scripts/ci/web/test-search-web.sh",
                    *([job] if arguments is None else arguments),
                ],
                cwd=ROOT,
                env=client_environment,
                capture_output=True,
                text=True,
                timeout=WEB_SCRIPT_TIMEOUT,
                check=False,
            )
            calls = (
                [json.loads(line) for line in log.read_text().splitlines()]
                if log.exists()
                else []
            )
            running = [
                marker.name
                for marker in temporary.glob("*-pid")
                if process_running(marker)
            ]
            self.assertEqual([], running, "a background process survived")
            return result, calls

    def assert_status(self, result, status):
        self.assertEqual(status, result.returncode, result.stderr)
        self.assertRegex(
            result.stdout, rf"CI_TOTAL seconds=\d+ exit={status}\n"
        )

    def assert_browser_cleaned(self, calls):
        self.assertTrue(docker_calls(calls, "rm", "--force"))
        self.assertTrue(docker_calls(calls, "network", "rm"))

    def test_invalid_arguments_fail_before_any_client_is_invoked(self):
        for arguments in (
            [],
            [""],
            ["browser"],
            ["website-other"],
            ["--suite", BROWSER],
            [BROWSER, "extra"],
        ):
            with self.subTest(arguments=arguments):
                result, calls = self.run_job("", arguments=arguments)
                self.assertEqual(64, result.returncode)
                self.assertEqual([], calls)

    def test_fixture_builds_use_exact_mirror_contexts(self):
        result, calls = self.run_job(FIXTURE)
        self.assert_status(result, 0)
        builds = docker_calls(calls, "buildx", "bake")
        self.assertEqual(
            ["api-tests", "conversation-api", "web", "web-nginx"],
            [args[-1] for args in builds],
        )
        for arguments in builds[:3]:
            with self.subTest(image=arguments[-1]):
                self.assertEqual(1, arguments.count("--set"))
                self.assertIn(
                    f"{arguments[-1]}.contexts.{PYTHON_CONTEXT}", arguments
                )
        self.assertEqual(
            ["nginx", "node"],
            sorted(
                arg.removeprefix("web-nginx.contexts.").split(":", 1)[0]
                for arg in builds[3]
                if "=docker-image://mirror.gcr.io/library/" in arg
            ),
        )
        self.assertEqual(
            ["conversation", "web"],
            [args[-1] for args in docker_calls(calls, "run") if "-I" in args],
        )
        self.assertEqual(
            ["setup", "python-images", "npm", "web-image"], phases(result)
        )
        self.assertEqual([], pytest_calls(calls))

    def test_fixture_installs_npm_packages_from_the_download_cache(self):
        with tempfile.TemporaryDirectory(prefix="depositar-ci-npm-") as raw:
            cache = Path(raw) / "runner cache"
            result, calls = self.run_job(
                FIXTURE, environment={"CI_NPM_CACHE": str(cache)}
            )
            self.assert_status(result, 0)
            self.assertTrue(cache.is_dir())
        (install,) = (
            args
            for args in docker_calls(calls, "run")
            if args[-len(WEB_NPM_INSTALL) :] == WEB_NPM_INSTALL
        )
        self.assertIn(NODE_IMAGE, install)
        self.assertIn(f"type=bind,src={cache},dst=/tmp/npm", install)
        self.assertIn("npm_config_cache=/tmp/npm", install)
        self.assertIn(
            f"type=bind,src={ROOT}/scripts/ci/install/install-npm.sh,"
            "dst=/install-npm.sh,readonly",
            install,
        )

        result, calls = self.run_job(FIXTURE, environment={"CI_NPM_CACHE": ""})
        self.assert_status(result, 0)
        self.assertTrue(
            any(
                arg.endswith("/cache/depositar-ai/npm,dst=/tmp/npm")
                for args in docker_calls(calls, "run")
                for arg in args
            )
        )

    def test_invalid_npm_cache_paths_fail_before_the_install(self):
        for value in (
            "relative",
            "/tmp/cache,other",
            "/tmp/cache\nother",
            "/tmp/cache\rother",
        ):
            with self.subTest(value=value):
                result, calls = self.run_job(
                    FIXTURE, environment={"CI_NPM_CACHE": value}
                )
                self.assert_status(result, 1)
                self.assertFalse(
                    any(args[-1] == NODE_IMAGE for _, args in calls)
                )

    def test_build_failures_keep_exit_phase_and_stop_downstream(self):
        targets = ("api-tests", "conversation-api", "web")
        for index, target in enumerate(targets):
            with self.subTest(target=target):
                result, calls = self.run_job(
                    FIXTURE,
                    environment={"DEPOSITAR_TEST_FAILED_BUILD": target},
                )
                self.assert_status(result, 29)
                self.assertIn("fixture Python build refused", result.stderr)
                builds = docker_calls(calls, "buildx", "bake")
                self.assertEqual(
                    list(targets[: index + 1]), [args[-1] for args in builds]
                )
                self.assertEqual(["docker", builds[-1]], calls[-1])
                phase = "python-images" if index < 2 else "web-image"
                self.assertEqual([phase], phases(result, 29))

    def test_public_entry_jobs_run_only_their_own_tests(self):
        for job in PUBLIC_ENTRY_JOBS:
            with self.subTest(job=job):
                result, calls = self.run_job(job)
                self.assert_status(result, 0)
                (invocation,) = pytest_calls(calls)
                self.assertIn(f"--ci-test-suite={job}", invocation)
                self.assertEqual(f"docker(job='{job}')", invocation[-1])
                self.assertEqual([], docker_calls(calls, "buildx"))
                self.assertEqual([], docker_calls(calls, "run"))
                self.assertEqual(
                    ["setup", "public-entry-images", "public-entry-runtime"],
                    [name for name in phases(result) if "browser" not in name],
                )
                self.assertEqual(
                    job == POLICY,
                    any("background-pull" in args for _, args in calls),
                )

    def test_test_failures_and_signals_keep_the_exit_status(self):
        for mode, status in (
            ("early-failure", 19),
            ("signal-term", 143),
            ("signal-int", 130),
        ):
            for job in PUBLIC_ENTRY_JOBS[1:]:
                with self.subTest(mode=mode, job=job):
                    result, _ = self.run_job(job, mode)
                    self.assert_status(result, status)
                    self.assertEqual(
                        ["public-entry-runtime"], phases(result, status)
                    )

    def test_early_exit_stops_the_background_pull(self):
        for mode, status in (
            ("early-failure", 19),
            ("signal-term", 143),
            ("signal-int", 130),
        ):
            for job in (POLICY, BROWSER):
                with self.subTest(mode=mode, job=job):
                    result, calls = self.run_job(job, mode)
                    self.assert_status(result, status)
                    self.assertTrue(docker_calls(calls, "pull"))
                    self.assertEqual([], pytest_calls(calls))
                    self.assertEqual([], docker_calls(calls, "run"))

    def test_failed_browser_pull_stops_the_policy_tests(self):
        result, calls = self.run_job(POLICY, "pull-failure")
        self.assert_status(result, 23)
        self.assertEqual([], pytest_calls(calls))

    def test_probe_pull_recovers_from_the_reported_registry_limit(self):
        result, calls = self.run_job("entry-gateway", "registry-limit")
        self.assert_status(result, 0)
        first, second = docker_calls(calls, "pull")
        self.assertEqual(first, second)
        self.assertIn("mirror.gcr.io/library/python@sha256:", first[1])
        self.assertIn("toomanyrequests: Rate exceeded", result.stderr)
        self.assertIn("Retrying in 5s", result.stderr)

    def test_common_job_restarts_redis_between_the_checkpoint_tests(self):
        result, calls = self.run_job(COMMON, "redis-client")
        self.assert_status(result, 0)
        commands = docker_calls(calls, "--host")
        inspect, first, retry, up, *suites, restart, ready, read, down = (
            commands
        )
        scripts, suite, write = suites
        self.assertEqual(inspect[4:6], ["image", "inspect"])
        self.assertEqual(first[4:], ["pull", inspect[-1]])
        self.assertEqual(
            inspect[-1],
            dockerfile.base("deploy/docker/redis/Dockerfile", "redis-base"),
        )
        self.assertEqual(first, retry)
        self.assertTrue(all(args[:4] == inspect[:4] for args in commands))
        for args, name in (
            (scripts, "test_redis_scripts.RedisScriptTests"),
            (suite, "test_shared_sessions.SharedSessionsTests"),
            (write, "test_shared_sessions.RestartCheckpointWriteTests"),
            (read, "test_shared_sessions.RestartCheckpointReadTests"),
        ):
            self.assertEqual(f"tests.website_backend.{name}", args[-1])
            self.assertIn("--read-only", args)
            self.assertRegex(args[args.index("--tmpfs") + 1], r"^/tmp:rw,")
        self.assertEqual(
            restart[-4:], ["restart", "--timeout", "10", "session-redis"]
        )
        self.assertEqual(up, ready)
        self.assertIn("--wait", ready)
        self.assertEqual(ready[ready.index("--pull") + 1], "never")
        self.assertEqual(down[-3:], ["down", "--timeout", "5"])
        self.assertIn("Rate exceeded", result.stderr)
        (invocation,) = pytest_calls(calls)
        self.assertEqual(f"docker(job='{COMMON}')", invocation[-1])

    def test_common_job_keeps_the_test_exit_status(self):
        result, _ = self.run_job(COMMON, "early-failure")
        self.assert_status(result, 19)
        self.assertEqual(["public-entry-runtime"], phases(result, 19))

    def test_browser_pull_overlaps_the_fixture_and_precedes_the_browser(self):
        result, calls = self.run_job(BROWSER)
        self.assert_status(result, 0)
        kinds = [kind for kind, _ in calls]
        browser = next(
            i for i, (_, args) in enumerate(calls) if args[-1:] == ["test"]
        )
        image = dockerfile.base(
            "deploy/docker/ci/Dockerfile", "playwright-base"
        )
        self.assertEqual(image, calls[browser][1][-3])
        self.assertEqual([["pull", image]], docker_calls(calls, "pull"))
        self.assertLess(kinds.index("pull-completed"), browser)
        self.assertEqual(
            1, sum("background-pull" in args for _, args in calls)
        )
        servers = docker_calls(calls, "run", "-d")
        self.assertEqual(3, len(servers))
        self.assertIn(
            "WEB_SHARED_SEARCHES_ROOT=/tmp/trace-fixture", servers[1]
        )
        self.assertEqual("depositar-search-web-nginx:ci", servers[2][-1])
        self.assertNotIn("--entrypoint", servers[2])
        self.assertEqual([], docker_calls(calls, "buildx"))
        self.assert_browser_cleaned(calls)
        self.assertCountEqual(
            [
                "setup",
                "browser-image",
                "browser-fixture",
                "browser-image-wait",
                "browser",
            ],
            phases(result),
        )

        result, _ = self.run_job(BROWSER, "missing-marker")
        self.assertEqual(1, result.returncode, result.stderr)
        self.assertIn("fixture did not write pull-pid", result.stderr)

    def test_cached_browser_image_is_not_pulled_again(self):
        result, calls = self.run_job(BROWSER, "cached")
        self.assert_status(result, 0)
        self.assertEqual([], docker_calls(calls, "pull"))
        self.assertIn("browser-image", phases(result))
        result, calls = self.run_job(
            BROWSER,
            "cached",
            environment={"DEPOSITAR_TEST_STALL_BROWSER_INSPECT": "1"},
        )
        self.assert_status(result, 124)
        self.assertEqual(
            "CI registry operation exceeded its time budget.\n", result.stderr
        )
        self.assertEqual([], docker_calls(calls, "pull"))

    def test_failed_browser_pull_fails_before_the_browser_and_cleans_up(self):
        for mode, status in (
            ("pull-failure", 23),
            ("timeout", 124),
            ("stubborn-timeout", 124),
        ):
            with self.subTest(mode=mode):
                result, calls = self.run_job(BROWSER, mode)
                self.assert_status(result, status)
                if status == 124:
                    self.assertEqual(
                        result.stderr,
                        "CI registry operation exceeded its time budget.\n",
                    )
                self.assertEqual(
                    mode == "stubborn-timeout",
                    any(kind == "pull-child" for kind, _ in calls),
                )
                self.assertFalse(
                    any(args[-2:] == ["npm", "test"] for _, args in calls)
                )
                self.assert_browser_cleaned(calls)
                self.assertEqual(
                    ["browser-image-wait"],
                    [
                        name
                        for name in phases(result, status)
                        if name != "browser-image"
                    ],
                )

    def test_failed_browser_command_cleans_the_fixture(self):
        result, calls = self.run_job(BROWSER, "browser-failure")
        self.assert_status(result, 27)
        self.assertTrue(any(args[-2:] == ["npm", "test"] for _, args in calls))
        self.assert_browser_cleaned(calls)
        self.assertEqual(["browser"], phases(result, 27))

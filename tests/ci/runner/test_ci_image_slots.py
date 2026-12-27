"""Exercise CI development admission without starting Docker."""

import os
import select
import shutil
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from depositarai.operations.shared.paths import repository_root

SCRIPT = repository_root() / "scripts/ci/runner/ci-image.sh"
CONTROLLER = Path(__file__).parents[1] / "fixtures" / "ci-slot-controller.sh"


class DevelopmentSlotsTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        stub = self.root / "bin/python3"
        stub.parent.mkdir()
        shutil.copyfile(CONTROLLER, stub)
        stub.chmod(0o700)

    def start_runner(self, name, *, slots=None, docker="0", shared="slots"):
        checkout = self.root / name
        script = checkout / "scripts/ci/runner/ci-image.sh"
        script.parent.mkdir(parents=True)
        # Do not wait for a real run that has locked the machine.
        code = SCRIPT.read_text().replace("</var/tmp\n", f"<{self.root}\n")
        script.write_text(code)
        env = {
            **os.environ,
            "PATH": f"{self.root / 'bin'}:{os.environ['PATH']}",
            "CI_DEV_SLOT_DIR": str(self.root / shared),
            "CI_IMAGE_CACHE": str(checkout / "environment-cache"),
            "CI_DEV_DOCKER": docker,
        }
        env.pop("CI_DEV_SLOTS", None)
        if slots is not None:
            env["CI_DEV_SLOTS"] = slots
        process = subprocess.Popen(
            ["bash", str(script), "dev", "--event", "pull_request"],
            cwd=checkout,
            env=env,
            bufsize=0,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.addCleanup(self.close_runner, process)
        return process

    @staticmethod
    def close_runner(process):
        if process.poll() is None:
            process.kill()
        process.communicate(timeout=5)

    def read_line(self, stream):
        self.assertTrue(select.select([stream], [], [], 10)[0])
        return stream.readline()

    def release_runner(self, process):
        process.stdin.write(b"release\n")
        self.assertEqual(process.wait(timeout=5), 0)

    def check_slot_release(self, *, crash, slots=None, count=2):
        holders = []
        for number in range(1, count + 1):
            name = f"holder-{number}"
            process = self.start_runner(name, slots=slots)
            self.assertEqual(self.read_line(process.stdout), b"started\n")
            holders.append(process)

        queued = self.start_runner("queued", slots=slots)
        report = self.read_line(queued.stderr)
        self.assertRegex(report, rb"ci-dev: waited [0-9]+ s ")
        for number, process in enumerate(holders, 1):
            self.assertIn(
                f"slot {number} (pid={process.pid} worktree=".encode(), report
            )
            self.assertIn(f"/holder-{number})".encode(), report)
        self.assertFalse(select.select([queued.stdout], [], [], 0)[0])

        first, *remaining = holders
        if crash:
            first.kill()
            self.assertEqual(first.wait(timeout=5), -9)
        else:
            self.release_runner(first)
        self.assertEqual(self.read_line(queued.stdout), b"started\n")
        for process in (*remaining, queued):
            self.assertIsNone(process.poll())
            self.release_runner(process)

    def test_third_worktree_waits_for_a_slot(self):
        self.check_slot_release(crash=False)

    def test_process_death_releases_a_slot(self):
        self.check_slot_release(crash=True)

    def test_configured_four_slots(self):
        self.check_slot_release(crash=False, slots="4", count=4)

    def test_only_one_run_uses_docker(self):
        first = self.start_runner("first", docker="1")
        self.assertEqual(self.read_line(first.stdout), b"started\n")
        queued = self.start_runner("queued", docker="1", shared="other")
        self.assertIn(b"CI_DEV_DOCKER", self.read_line(queued.stderr))
        plain = self.start_runner("plain")
        self.assertEqual(self.read_line(plain.stdout), b"started\n")
        self.release_runner(first)
        self.assertEqual(self.read_line(queued.stdout), b"started\n")
        self.release_runner(queued)
        self.release_runner(plain)

    def test_waiting_run_reports_elapsed_time_again(self):
        first = self.start_runner("first", slots="1")
        self.assertEqual(self.read_line(first.stdout), b"started\n")
        queued = self.start_runner("queued", slots="1")
        report = self.read_line(queued.stderr)
        self.assertIn(b"slot 1", report)
        self.assertIn(b"make test TESTS=", report)
        report = self.read_line(queued.stderr)
        self.assertRegex(report, rb"waited [1-9][0-9]* s")
        self.assertFalse(select.select([queued.stdout], [], [], 0)[0])
        self.release_runner(first)
        self.assertEqual(self.read_line(queued.stdout), b"started\n")
        self.release_runner(queued)

    def test_invalid_slot_counts_fail_before_starting(self):
        for number, slots in enumerate(("", "0", "5", "02", "many")):
            with self.subTest(slots=slots):
                process = self.start_runner(f"invalid-{number}", slots=slots)
                self.assertEqual(process.wait(timeout=5), 2)
                self.assertEqual(process.stdout.read(), b"")
                self.assertIn(b"CI_DEV_SLOTS", process.stderr.read())

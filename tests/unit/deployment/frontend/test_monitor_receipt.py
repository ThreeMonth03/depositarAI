"""Check that the cron wrapper binds its run receipt to the output bytes."""

import fcntl
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest


ROOT = Path(__file__).resolve().parents[4]
WRAPPER = ROOT / "deploy/cron/depositarai-frontend-check.sh.example"
CHECKER = """
import json
import os
from pathlib import Path
import sys

root = Path(os.environ["FIXTURE_ROOT"])
call = {
    "argv": sys.argv[1:],
    "isolated": sys.flags.isolated,
    "no_site": sys.flags.no_site,
    "dont_write_bytecode": sys.flags.dont_write_bytecode,
}
with (root / "checker.calls").open("a", encoding="ascii") as stream:
    stream.write(json.dumps(call) + "\\n")
sys.stdout.buffer.write((root / "checker.out").read_bytes())
raise SystemExit(int(os.environ["FIXTURE_CHECK_EXIT"]))
"""
# Pinned stand-ins are shell functions placed ahead of the wrapper body, so no
# test command has to be executed from temporary storage. Each one records its
# exact argv, so a wrapper that passes the wrong options is caught, and then
# runs the real command. Only a rename or digest fault selected for the run is
# injected; otherwise the real command behaves normally.
FAKES = """
record() {
    fake_name=$1
    shift
    fake_line=$fake_name
    for fake_arg; do fake_line="$fake_line [$fake_arg]"; done
    printf '%s\\n' "$fake_line" >>"$FIXTURE_ROOT/argv.calls"
}
logger() {
    record logger "$@"
    printf '%s\\n' "$*" >>"$FIXTURE_ROOT/logger.calls"
}
date() {
    record date "$@"
    printf '%s\\n' "$FIXTURE_NOW"
}
mv() {
    record mv "$@"
    for fake_target; do :; done
    case $fake_target in
    */"$FIXTURE_FAIL_RENAME") return 1 ;;
    esac
    command mv "$@"
}
sha256sum() {
    record sha256sum "$@"
    [ -z "$FIXTURE_FAIL_DIGEST" ] || return 1
    command sha256sum "$@"
}
"""
FIRST = b'{"status":"frontend_checked"}\n'
SECOND = b'{"status":"frontend_check_failed"}\n'
PUBLISHED = ("last-check.json", "last-run.json")
LOCK = ".check.lock"
STAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")
DATE_ARGV = "date [-u] [+%Y-%m-%dT%H:%M:%SZ]"
LOGGER_ARGV = (
    r"logger \[-t\] \[depositarai-frontend-check\] \[--\] "
    r"\[frontend check completed; exit_code=(\d+)\]"
)


def digest(data):
    return hashlib.sha256(data).hexdigest()


class MonitorReceiptTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="monitor-receipt-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.root.chmod(0o700)
        self.monitor = self.root / "monitor"
        self.reset_monitor()
        scripts = self.root / "source/scripts"
        scripts.mkdir(parents=True, mode=0o700)
        (scripts / "check_search_web.py").write_text(
            textwrap.dedent(CHECKER), encoding="utf-8"
        )
        wrapper = WRAPPER.read_text(encoding="utf-8")
        self.assertTrue(wrapper.startswith("#!/bin/sh\n"))
        wrapper = "#!/bin/sh\n" + FAKES + wrapper[len("#!/bin/sh\n") :]
        for name, path in (
            ("operator_source", self.root / "source"),
            ("frontend_config", self.root / "check.json"),
            ("monitor_root", self.monitor),
        ):
            pattern = re.compile(rf"^{name}=\S+$", re.MULTILINE)
            wrapper, count = pattern.subn(f"{name}={path}", wrapper)
            self.assertEqual(count, 1)
        self.script = self.root / "check-frontend.sh"
        self.script.write_text(wrapper, encoding="utf-8")

    def reset_monitor(self):
        shutil.rmtree(self.monitor, ignore_errors=True)
        self.monitor.mkdir(mode=0o700)
        self.monitor.chmod(0o700)

    def run_wrapper(
        self,
        output,
        *,
        check_exit=0,
        now="2026-01-01T00:00:00Z",
        fail="",
        fail_digest="",
    ):
        (self.root / "checker.out").write_bytes(output)
        (self.root / "argv.calls").unlink(missing_ok=True)
        result = subprocess.run(
            ["/bin/sh", str(self.script)],
            cwd=self.root,
            env={
                "PATH": f"{Path(sys.executable).parent}:/usr/bin:/bin",
                "LANG": "C.UTF-8",
                "FIXTURE_ROOT": str(self.root),
                "FIXTURE_CHECK_EXIT": str(check_exit),
                "FIXTURE_NOW": now,
                "FIXTURE_FAIL_RENAME": fail or "none",
                "FIXTURE_FAIL_DIGEST": fail_digest,
            },
            capture_output=True,
            timeout=60,
        )
        self.assertEqual(result.stdout + result.stderr, b"")
        return result.returncode

    def read(self, name):
        return (self.monitor / name).read_bytes()

    def receipt(self):
        return json.loads(self.read("last-run.json"))

    def names(self):
        return sorted(path.name for path in self.monitor.iterdir())

    def logged(self):
        path = self.root / "logger.calls"
        return path.read_text(encoding="utf-8").splitlines()

    def argv(self, command):
        """Return the recorded argv lines of one command in the last run."""
        path = self.root / "argv.calls"
        if not path.exists():
            return []
        lines = path.read_text(encoding="utf-8").splitlines()
        return [
            line
            for line in lines
            if line == command or line.startswith(command + " ")
        ]

    def assert_mv_argv(self, *targets):
        """Require exactly these renames, each `mv -fT -- temp canonical`."""
        monitor = re.escape(str(self.monitor))
        kinds = {"last-check.json": "check", "last-run.json": "run"}
        calls = self.argv("mv")
        self.assertEqual(len(calls), len(targets), calls)
        for call, target in zip(calls, targets):
            kind = kinds[target]
            self.assertRegex(
                call,
                rf"^mv \[-fT\] \[--\] \[{monitor}/\.{kind}\.\w{{6}}\] "
                rf"\[{monitor}/{re.escape(target)}\]$",
            )

    def assert_exit_logged(self, code):
        calls = self.argv("logger")
        self.assertEqual(len(calls), 1, calls)
        self.assertRegex(calls[0], rf"^{LOGGER_ARGV}$")
        self.assertEqual(re.match(LOGGER_ARGV, calls[0]).group(1), str(code))
        self.assertIn(f"exit_code={code}", self.logged()[-1])

    def checker_calls(self):
        path = self.root / "checker.calls"
        lines = path.read_text(encoding="ascii").splitlines()
        return [json.loads(line) for line in lines]

    def assert_unconfirmed(self, output):
        """Fail unless the stored receipt would reject these output bytes."""
        receipt = self.receipt()
        self.assertNotEqual(receipt.get("output_sha256"), digest(output))

    def test_receipt_binds_published_output_bytes(self):
        output = FIRST + b"\xff\x00 bytes\n"
        self.assertEqual(self.run_wrapper(output), 0)
        self.assertEqual(self.read("last-check.json"), output)
        self.assertEqual(
            self.receipt(),
            {
                "checked_at": "2026-01-01T00:00:00Z",
                "exit_code": 0,
                "output_sha256": digest(output),
            },
        )
        self.assertRegex(self.receipt()["checked_at"], STAMP)
        self.assertEqual(self.names(), [LOCK, *PUBLISHED])
        for name in PUBLISHED:
            mode = (self.monitor / name).stat().st_mode & 0o777
            self.assertEqual(mode, 0o600)
        self.assertEqual(len(self.logged()), 1)
        self.assert_exit_logged(0)

    def test_exact_command_arguments(self):
        self.assertEqual(self.run_wrapper(FIRST), 0)
        self.assert_mv_argv("last-check.json", "last-run.json")
        self.assertEqual(self.argv("sha256sum"), ["sha256sum"])
        self.assertEqual(self.argv("date"), [DATE_ARGV])
        self.assertEqual(
            self.checker_calls(),
            [
                {
                    "argv": ["--config", str(self.root / "check.json")],
                    "isolated": 1,
                    "no_site": 1,
                    "dont_write_bytecode": 1,
                }
            ],
        )

    def test_empty_output_still_has_a_digest(self):
        self.assertEqual(self.run_wrapper(b""), 0)
        self.assertEqual(self.receipt()["output_sha256"], digest(b""))

    def test_same_bytes_still_refresh_checked_at(self):
        self.run_wrapper(FIRST, now="2026-01-01T00:00:00Z")
        before = self.receipt()
        self.run_wrapper(FIRST, now="2026-01-01T00:05:00Z")
        after = self.receipt()
        self.assertEqual(after["output_sha256"], before["output_sha256"])
        self.assertEqual(after["checked_at"], "2026-01-01T00:05:00Z")

    def test_checker_failure_keeps_its_exit_code_and_binds_output(self):
        self.assertEqual(self.run_wrapper(SECOND, check_exit=7), 7)
        self.assertEqual(self.read("last-check.json"), SECOND)
        receipt = self.receipt()
        self.assertEqual(receipt["exit_code"], 7)
        self.assertEqual(receipt["output_sha256"], digest(SECOND))
        self.assert_exit_logged(7)

    def test_failed_receipt_rename_is_an_internal_error(self):
        self.run_wrapper(FIRST, now="2026-01-01T00:00:00Z")
        old_receipt = self.read("last-run.json")
        code = self.run_wrapper(
            SECOND, now="2026-01-01T00:05:00Z", fail="last-run.json"
        )
        self.assertEqual(code, 74)
        self.assert_mv_argv("last-check.json", "last-run.json")
        # The new output is visible, but the old receipt does not match it.
        self.assertEqual(self.read("last-check.json"), SECOND)
        self.assertEqual(self.read("last-run.json"), old_receipt)
        self.assert_unconfirmed(SECOND)
        self.assertEqual(self.names(), [LOCK, *PUBLISHED])
        self.assert_exit_logged(74)

    def test_failed_receipt_rename_keeps_checker_failure_code(self):
        self.run_wrapper(FIRST)
        code = self.run_wrapper(SECOND, check_exit=3, fail="last-run.json")
        self.assertEqual(code, 3)
        self.assert_mv_argv("last-check.json", "last-run.json")
        self.assert_unconfirmed(SECOND)
        self.assert_exit_logged(3)

    def test_failed_output_rename_publishes_no_new_receipt(self):
        self.run_wrapper(FIRST)
        before = {name: self.read(name) for name in PUBLISHED}
        code = self.run_wrapper(SECOND, fail="last-check.json")
        self.assertEqual(code, 74)
        self.assert_mv_argv("last-check.json")
        self.assertEqual({n: self.read(n) for n in before}, before)
        self.assertEqual(self.names(), [LOCK, *PUBLISHED])
        code = self.run_wrapper(SECOND, check_exit=5, fail="last-check.json")
        self.assertEqual(code, 5)
        self.assert_mv_argv("last-check.json")
        self.assertEqual({n: self.read(n) for n in before}, before)

    def test_digest_failure_publishes_nothing(self):
        self.assertEqual(self.run_wrapper(FIRST, fail_digest="1"), 74)
        self.assertEqual(self.names(), [LOCK])
        self.assertEqual(self.argv("mv"), [])
        code = self.run_wrapper(FIRST, check_exit=4, fail_digest="1")
        self.assertEqual(code, 4)
        self.assertEqual(self.names(), [LOCK])
        self.assertEqual(self.argv("mv"), [])

    def publish_over_directory(self, name, check_exit, expected):
        """Run the real mv with a directory sitting at one canonical name."""
        self.reset_monitor()
        self.run_wrapper(FIRST, now="2026-01-01T00:00:00Z")
        old = {n: self.read(n) for n in PUBLISHED}
        directory = self.monitor / name
        directory.unlink()
        directory.mkdir(mode=0o700)
        code = self.run_wrapper(
            SECOND, check_exit=check_exit, now="2026-01-01T00:05:00Z"
        )
        self.assertEqual(code, expected)
        # Nothing may be moved into the directory, and it stays a directory.
        self.assertTrue(directory.is_dir() and not directory.is_symlink())
        self.assertEqual(list(directory.iterdir()), [])
        self.assertEqual(self.names(), [LOCK, *PUBLISHED])
        self.assert_exit_logged(expected)
        return old

    def test_directory_at_last_check_json_is_not_a_target(self):
        for check_exit, expected in ((0, 74), (3, 3)):
            with self.subTest(check_exit=check_exit):
                old = self.publish_over_directory(
                    "last-check.json", check_exit, expected
                )
                self.assert_mv_argv("last-check.json")
                # No fresh receipt: the previous one is untouched and does not
                # match the new output.
                self.assertEqual(
                    self.read("last-run.json"), old["last-run.json"]
                )
                self.assert_unconfirmed(SECOND)
                self.assertEqual(self.argv("date"), [])

    def test_directory_at_last_run_json_is_not_a_target(self):
        for check_exit, expected in ((0, 74), (3, 3)):
            with self.subTest(check_exit=check_exit):
                self.publish_over_directory(
                    "last-run.json", check_exit, expected
                )
                self.assert_mv_argv("last-check.json", "last-run.json")
                # The output was published, but no receipt file exists for it.
                self.assertEqual(self.read("last-check.json"), SECOND)
                self.assertFalse((self.monitor / "last-run.json").is_file())

    def test_held_lock_skips_without_refreshing_evidence(self):
        self.run_wrapper(FIRST, now="2026-01-01T00:00:00Z")
        before = {name: self.read(name) for name in PUBLISHED}
        calls = self.checker_calls()
        logs = self.logged()
        with (self.monitor / LOCK).open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            code = self.run_wrapper(SECOND, now="2026-01-01T00:05:00Z")
        self.assertEqual(code, 0)
        self.assertEqual({n: self.read(n) for n in before}, before)
        self.assertEqual(self.checker_calls(), calls)
        self.assertEqual(self.logged(), logs)
        for command in ("mv", "date", "sha256sum", "logger"):
            self.assertEqual(self.argv(command), [])
        self.assertEqual(self.names(), [LOCK, *PUBLISHED])


if __name__ == "__main__":
    unittest.main()

"""Importing bounded capture provides a helper without starting operator IO."""

import contextlib
import os
import signal
import subprocess
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from depositarai.operations.shared import bounded_process
from depositarai.operations.shared.paths import repository_root

ROOT = repository_root()


class BoundedProcessCleanupTests(unittest.TestCase):
    def sleeping_process(self):
        return self.start("import time; time.sleep(10)")

    def start(self, program):
        process = subprocess.Popen(
            [sys.executable, "-c", program],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        # Keep the negative control safe when a broken helper skips cleanup.
        self.addCleanup(self.cleanup_process, process)
        return process

    def capture(self, program, *, maximum=1024, timeout=5):
        process = self.start(program)
        with (
            patch.object(
                bounded_process.os, "killpg", wraps=os.killpg
            ) as killed,
            bounded_process.captured_pipes(
                process,
                timeout=timeout,
                max_bytes=maximum,
                timeout_error=TimeoutError,
                output_error=LookupError,
            ) as (remaining, stdout, stderr),
        ):
            self.assertEqual(0, process.wait(timeout=remaining))
        killed.assert_called_once_with(process.pid, signal.SIGKILL)
        return b"".join(stdout), b"".join(stderr)

    def test_both_full_pipes_are_captured_in_binary(self):
        program = (
            "import os; os.write(1, b'\\xff' * 65536); "
            "os.write(2, b'\\x00' * 65536); os.write(1, b'end')"
        )
        self.assertEqual(
            (b"\xff" * 65536 + b"end", b"\x00" * 65536),
            self.capture(program, maximum=2 * 65536 + 3),
        )

    def test_output_over_the_limit_stops_a_real_process(self):
        with self.assertRaises(LookupError):
            self.capture("import os; os.write(1, b'x' * 65536)", maximum=4096)

    def test_a_child_that_keeps_the_pipe_open_meets_the_deadline(self):
        # The main process exits at once, but its child holds the pipe.
        program = (
            "import os, time; child = os.fork(); "
            "time.sleep(10) if child == 0 else os._exit(0)"
        )
        for source in ("import time; time.sleep(10)", program):
            with self.subTest(source=source), self.assertRaises(TimeoutError):
                self.capture(source, timeout=0.5)

    @staticmethod
    def cleanup_process(process):
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        if process.poll() is None:
            process.wait(timeout=5)
        process.stdout.close()
        process.stderr.close()

    def assert_cleaned(self, process, killed):
        killed.assert_called_once_with(process.pid, signal.SIGKILL)
        self.assertEqual(-signal.SIGKILL, process.returncode)
        with self.assertRaises(ChildProcessError):
            os.waitpid(process.pid, os.WNOHANG)
        self.assertTrue(process.stdout.closed)
        self.assertTrue(process.stderr.closed)

    def test_selector_construction_failure_kills_reaps_and_closes_pipes(self):
        process = self.sleeping_process()
        failure = OSError("selector unavailable")
        with (
            patch.object(
                bounded_process.selectors,
                "DefaultSelector",
                side_effect=failure,
            ),
            patch.object(
                bounded_process.os, "killpg", wraps=os.killpg
            ) as killed,
        ):
            with self.assertRaises(OSError) as caught:
                with bounded_process.captured_pipes(
                    process,
                    timeout=1,
                    max_bytes=1024,
                    timeout_error=TimeoutError,
                    output_error=ValueError,
                ):
                    self.fail("selector construction unexpectedly succeeded")
            self.assertIs(failure, caught.exception)
            self.assert_cleaned(process, killed)

    def test_selector_close_failure_still_kills_reaps_and_closes_pipes(self):
        process = self.sleeping_process()
        selector = bounded_process.selectors.DefaultSelector()
        original_close = selector.close
        self.addCleanup(original_close)
        failure = OSError("selector close failed")

        def close_then_fail():
            original_close()
            raise failure

        selector.close = Mock(side_effect=close_then_fail)
        with (
            patch.object(
                bounded_process.selectors,
                "DefaultSelector",
                return_value=selector,
            ),
            patch.object(
                bounded_process.os, "killpg", wraps=os.killpg
            ) as killed,
        ):
            with self.assertRaises(OSError) as caught:
                with bounded_process.captured_pipes(
                    process,
                    timeout=0.1,
                    max_bytes=1024,
                    timeout_error=TimeoutError,
                    output_error=ValueError,
                ):
                    self.fail("sleeping process unexpectedly reached EOF")
            self.assertIs(failure, caught.exception)
            selector.close.assert_called_once_with()
            self.assert_cleaned(process, killed)


class BoundedProcessImportTests(unittest.TestCase):
    def test_isolated_import_needs_no_application_dependencies_or_runtime_io(
        self,
    ):
        fixture = (
            repository_root()
            / "tests/operations/fixtures/import_bounded_process.py"
        )
        result = subprocess.run(
            [
                sys.executable,
                "-I",
                "-S",
                "-B",
                str(fixture.resolve()),
                str(ROOT),
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("", result.stdout)
        self.assertEqual("", result.stderr)


class BoundedPipeContractTests(unittest.TestCase):
    def setUp(self):
        self.pipes = {name: Mock() for name in ("stdout", "stderr")}
        for descriptor, stream in enumerate(self.pipes.values(), 11):
            stream.fileno.return_value = descriptor
        self.process = Mock(pid=424242, **self.pipes)
        self.process.poll.return_value = 0
        self.keys = {
            name: SimpleNamespace(
                fd=stream.fileno(), fileobj=stream, data=name
            )
            for name, stream in self.pipes.items()
        }
        self.selector = Mock()
        self.selector.get_map.side_effect = [True, True, False]
        self.selector.select.return_value = [
            (self.keys[name], bounded_process.selectors.EVENT_READ)
            for name in ("stdout", "stderr")
        ]
        self.constructor = Mock(return_value=self.selector)
        self.clock = Mock(side_effect=[10.0, 10.1, 10.2, 10.3])
        self.read = Mock(side_effect=[b"abc", b"de", b"", b""])
        self.killed = Mock()
        patches = (
            patch.object(
                bounded_process.selectors, "DefaultSelector", self.constructor
            ),
            patch.object(bounded_process.os, "set_blocking"),
            patch.object(bounded_process.os, "read", self.read),
            patch.object(bounded_process.os, "killpg", self.killed),
            patch.object(bounded_process.time, "monotonic", self.clock),
        )
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.cleaned = Mock()
        for mock, name in (
            (self.selector.close, "selector_close"),
            (self.killed, "kill"),
            (self.process.poll, "poll"),
            (self.process.wait, "wait"),
            (self.pipes["stdout"].close, "stdout_close"),
            (self.pipes["stderr"].close, "stderr_close"),
        ):
            self.cleaned.attach_mock(mock, name)
        self.timeout_failure = TimeoutError("synthetic capture timeout")
        self.output_failure = LookupError("synthetic combined output cap")
        self.timeout_error = Mock(return_value=self.timeout_failure)
        self.output_error = Mock(return_value=self.output_failure)

    def capture(self, *, maximum=5):
        return bounded_process.captured_pipes(
            self.process,
            timeout=1,
            max_bytes=maximum,
            timeout_error=self.timeout_error,
            output_error=self.output_error,
        )

    def assert_normal_cleanup(self):
        self.assertEqual(
            self.cleaned.mock_calls,
            [
                call.selector_close(),
                call.kill(self.process.pid, signal.SIGKILL),
                call.poll(),
                call.stdout_close(),
                call.stderr_close(),
            ],
        )

    def test_combined_cap_preserves_raw_chunks_eof_order_and_remaining_time(
        self,
    ):
        with self.capture() as (remaining, stdout, stderr):
            self.assertAlmostEqual(remaining, 0.7)
            self.assertEqual(stdout, [b"abc"])
            self.assertEqual(stderr, [b"de"])
        self.assertEqual(
            self.read.call_args_list,
            [call(11, 65536), call(12, 65536)] * 2,
        )
        self.assertEqual(
            self.selector.unregister.call_args_list,
            [call(self.pipes["stdout"]), call(self.pipes["stderr"])],
        )
        self.assertEqual(self.clock.call_count, 4)
        self.output_error.assert_not_called()
        self.assert_normal_cleanup()

    def test_one_byte_over_the_combined_cap_uses_the_exact_output_error(self):
        with self.assertRaises(LookupError) as raised:
            with self.capture(maximum=4):
                self.fail("combined output cap was not enforced")
        self.assertIs(raised.exception, self.output_failure)
        self.output_error.assert_called_once_with()
        self.timeout_error.assert_not_called()
        self.assertEqual(self.read.call_count, 2)
        self.assert_normal_cleanup()

    def test_read_error_is_not_wrapped_or_converted_to_a_factory_error(self):
        failure = OSError("synthetic read failure")
        self.read.side_effect = failure
        with self.assertRaises(OSError) as raised:
            with self.capture():
                self.fail("read failure was accepted")
        self.assertIs(raised.exception, failure)
        self.timeout_error.assert_not_called()
        self.output_error.assert_not_called()
        self.assert_normal_cleanup()

    def test_final_deadline_is_checked_without_another_select(self):
        self.selector.get_map.side_effect = [False]
        self.clock.side_effect = [10, 11]
        with self.assertRaises(TimeoutError) as raised:
            with self.capture():
                self.fail("expired final deadline was accepted")
        self.assertIs(raised.exception, self.timeout_failure)
        self.selector.select.assert_not_called()
        self.assert_normal_cleanup()

    def test_cleanup_keeps_selector_then_kill_error_precedence_and_context(
        self,
    ):
        body = ValueError("synthetic body failure")
        selector = LookupError("synthetic selector close failure")
        kill = RuntimeError("synthetic group kill failure")
        self.selector.close.side_effect = selector
        self.killed.side_effect = kill
        self.pipes["stdout"].close.side_effect = OSError(
            "synthetic pipe close"
        )
        with self.assertRaises(RuntimeError) as raised:
            with self.capture():
                raise body
        self.assertIs(raised.exception, kill)
        self.assertIs(kill.__context__, selector)
        self.assertIs(selector.__context__, body)
        self.assertIsNone(kill.__cause__)
        self.process.poll.assert_not_called()
        self.assertEqual(
            self.cleaned.mock_calls,
            [
                call.selector_close(),
                call.kill(self.process.pid, signal.SIGKILL),
                call.stdout_close(),
                call.stderr_close(),
            ],
        )

    def test_wait_failure_still_closes_both_pipes(self):
        failure = subprocess.TimeoutExpired("synthetic child", 5)
        self.process.poll.return_value = None
        self.process.wait.side_effect = failure
        with self.assertRaises(subprocess.TimeoutExpired) as raised:
            with self.capture():
                pass
        self.assertIs(raised.exception, failure)
        self.process.wait.assert_called_once_with(timeout=5)
        self.assertEqual(
            self.cleaned.mock_calls[-2:],
            [call.stdout_close(), call.stderr_close()],
        )

    def test_keyboard_interrupt_in_the_body_keeps_original_cleanup(self):
        failure = KeyboardInterrupt("synthetic interruption")
        with self.assertRaises(KeyboardInterrupt) as raised:
            with self.capture():
                raise failure
        self.assertIs(raised.exception, failure)
        self.assert_normal_cleanup()

    def test_generator_close_runs_the_same_cleanup(self):
        context = self.capture()
        context.__enter__()
        context.gen.close()
        self.assert_normal_cleanup()


if __name__ == "__main__":
    unittest.main()

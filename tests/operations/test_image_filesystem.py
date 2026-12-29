"""Check the release guard against synthetic filesystem readings."""

import unittest
from contextlib import redirect_stderr, redirect_stdout
from importlib.util import module_from_spec, spec_from_file_location
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from depositarai.operations.shared.paths import repository_root

SPEC = spec_from_file_location(
    "image_filesystem",
    repository_root() / "scripts/operations/image-filesystem.py",
)
image_filesystem = module_from_spec(SPEC)
SPEC.loader.exec_module(image_filesystem)


def reading(available: int) -> SimpleNamespace:
    return SimpleNamespace(
        f_blocks=1000,
        f_bavail=available,
        f_bfree=900,
        f_frsize=1_000_000_000,
        f_files=0,
        f_favail=0,
    )


class ImageFilesystemGuardTests(unittest.TestCase):
    def test_blocks_at_eighty_percent_and_prints_the_measured_usage(self):
        for available, code, usage in ((201, 0, "79.9%"), (200, 1, "80.0%")):
            with self.subTest(available=available):
                with (
                    patch.object(
                        image_filesystem.os,
                        "statvfs",
                        return_value=reading(available),
                    ),
                    patch("sys.argv", ["image-filesystem.py", "check", "/"]),
                    redirect_stdout(StringIO()) as output,
                ):
                    self.assertEqual(image_filesystem.main(), code)
                self.assertIn(usage, output.getvalue())

    def test_release_needs_twelve_gb_below_the_limit(self):
        for free, code in ((212, 1), (213, 0)):
            with (
                patch.object(
                    image_filesystem.os, "statvfs", return_value=reading(free)
                ),
                patch("sys.argv", ["image-filesystem.py", "reserve", "/"]),
                redirect_stdout(StringIO()),
                redirect_stderr(StringIO()) as error,
            ):
                self.assertEqual(image_filesystem.main(), code)
                if code:
                    self.assertIn("1 byte", error.getvalue())
                    self.assertIn("Make room", error.getvalue())

    def test_preview_uses_the_same_space_as_the_release(self):
        for free in (212, 213):
            with (
                patch.object(
                    image_filesystem.os, "statvfs", return_value=reading(free)
                ),
                patch("sys.argv", ["image-filesystem.py", "preview", "/"]),
                redirect_stdout(StringIO()) as output,
            ):
                self.assertEqual(image_filesystem.main(), 0)
            self.assertIn("12 GB", output.getvalue())
            self.assertIn("80%", output.getvalue())
            assert output.getvalue().endswith(": 1\n") == (free == 212)

    def test_preview_says_how_to_measure_a_closed_folder(self):
        with (
            patch.object(Path, "stat", side_effect=PermissionError),
            patch("sys.argv", ["image-filesystem.py", "preview", "/"]),
            redirect_stdout(StringIO()) as output,
        ):
            self.assertEqual(image_filesystem.main(), 0)
        self.assertIn("recovery.md#the-disk", output.getvalue())
        self.assertNotIn("Install Kubernetes", output.getvalue())

    def test_a_folder_without_an_absolute_path_is_not_measured(self):
        for path in ("", "."):
            with (
                self.subTest(path=path),
                patch.object(
                    image_filesystem.os, "statvfs", return_value=reading(900)
                ) as statvfs,
                patch("sys.argv", ["image-filesystem.py", "reserve", path]),
                redirect_stderr(StringIO()) as error,
            ):
                self.assertEqual(image_filesystem.main(), 1)
                self.assertIn("absolute path", error.getvalue())
                statvfs.assert_not_called()

    def test_measurement_failure_blocks_the_release(self):
        with (
            patch.object(image_filesystem.os, "statvfs", side_effect=OSError),
            patch("sys.argv", ["image-filesystem.py", "check", "/"]),
            redirect_stderr(StringIO()) as output,
        ):
            self.assertEqual(image_filesystem.main(), 1)
        self.assertIn("Cannot measure image filesystem", output.getvalue())

    def test_both_release_boundaries_check_fresh_usage_before_exec(self):
        for release_argv in (
            ["fixture-import", "image"],
            ["fixture-helm", "apply"],
        ):
            with (
                self.subTest(command=release_argv),
                patch.object(
                    image_filesystem.os,
                    "statvfs",
                    side_effect=[reading(200), OSError, reading(201)],
                ) as statvfs,
                patch.object(
                    image_filesystem.os, "execvp", side_effect=SystemExit(7)
                ) as exec_command,
                patch(
                    "sys.argv",
                    ["image-filesystem.py", "guard", "/", *release_argv],
                ),
                redirect_stdout(StringIO()) as output,
                redirect_stderr(StringIO()),
            ):
                self.assertEqual(image_filesystem.main(), 1)
                self.assertEqual(image_filesystem.main(), 1)
                exec_command.assert_not_called()
                with self.assertRaises(SystemExit) as called:
                    image_filesystem.main()
                self.assertEqual(called.exception.code, 7)
                exec_command.assert_called_once_with(
                    release_argv[0], release_argv
                )
                self.assertEqual(statvfs.call_count, 3)
                self.assertIn("80.0%", output.getvalue())
                self.assertIn("79.9%", output.getvalue())

    def test_preview_counts_what_else_comes_to_the_same_disk(self):
        for beside, enough in ((0, True), (14, True), (15, False)):
            options = ["preview", f"--beside={beside}000000000", "/"]
            with (
                self.subTest(beside=beside),
                patch.object(
                    image_filesystem.os, "statvfs", return_value=reading(227)
                ),
                patch("sys.argv", ["image-filesystem.py", *options]),
                redirect_stdout(StringIO()) as output,
            ):
                self.assertEqual(image_filesystem.main(), 0)
            self.assertIn("The images need 12 GB for /.", output.getvalue())
            self.assertEqual("enough room" in output.getvalue(), enough)

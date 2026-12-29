"""Check which profile selections reach the catalog lifecycle."""

import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from depositarai.operations import cli
from depositarai.operations.metadata_sync import stage_catalog

EXISTING = str(Path(__file__).resolve())


class ResourceBatchCLITests(unittest.TestCase):
    def test_individual_profiles_are_refused_before_reading_paths(self):
        with (
            patch.object(Path, "stat") as stat,
            redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit) as stopped,
        ):
            cli.main(
                [
                    "stage-catalog",
                    "--state-root",
                    "/state",
                    "--profile-file",
                    EXISTING,
                ]
            )
        self.assertEqual(2, stopped.exception.code)
        stat.assert_not_called()

    def test_active_profiles_cannot_accompany_a_set(self):
        arguments = ["stage-catalog", "--state-root", "/private/state"]
        arguments += ["--profile-set", EXISTING, "--carry-active-profiles"]
        with (
            redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit) as caught,
        ):
            cli.parser().parse_args(arguments)
        self.assertEqual(2, caught.exception.code)

    def assert_lifecycle_profile_dispatch(self, *options):
        arguments = [
            "stage-catalog",
            "--state-root",
            "/private/state",
            "--profile-set",
            EXISTING,
            *options,
        ]
        with (
            patch.object(
                stage_catalog,
                "sync_metadata",
                return_value={"status": "ready"},
            ) as run,
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(0, cli.main(arguments))
        selection = run.call_args.kwargs["selection"]
        self.assertEqual(Path(EXISTING), selection.profile_set)
        return selection

    def test_profile_set_reaches_each_existing_lifecycle_owner(self):
        self.assert_lifecycle_profile_dispatch()

    def test_profile_baseline_reaches_each_existing_lifecycle_owner(self):
        forwarded = self.assert_lifecycle_profile_dispatch(
            "--profile-baseline-bundle", EXISTING
        )
        self.assertEqual(Path(EXISTING), forwarded.profile_baseline_bundle)

    def test_profile_baseline_requires_a_set_before_lifecycle_dispatch(self):
        arguments = [
            "stage-catalog",
            "--state-root",
            "/private/state",
            "--profile-baseline-bundle",
            EXISTING,
        ]
        for selection in ([], ["--profile-file", EXISTING]):
            with (
                self.subTest(selection=selection),
                patch.object(stage_catalog, "sync_metadata") as run,
                redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit) as caught,
            ):
                cli.main([*arguments, *selection])
            self.assertEqual(2, caught.exception.code)
            run.assert_not_called()

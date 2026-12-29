"""Check which profile selections reach the catalog lifecycle."""

import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from depositarai.operations import cli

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
        from depositarai.operations import cli

        arguments = ["stage-catalog", "--state-root", "/private/state"]
        arguments += ["--profile-set", EXISTING, "--carry-active-profiles"]
        with (
            redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit) as caught,
        ):
            cli.parser().parse_args(arguments)
        self.assertEqual(2, caught.exception.code)

    def assert_lifecycle_profile_dispatch(self, command, action, *options):
        from unittest.mock import patch

        from depositarai.operations import cli
        from depositarai.operations.metadata_sync import stage_catalog

        with (
            patch.object(
                stage_catalog, action, return_value={"status": "ready"}
            ) as run,
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(
                0,
                cli.main(
                    [
                        command,
                        "--state-root",
                        "/private/state",
                        "--profile-set",
                        EXISTING,
                        *options,
                    ]
                ),
            )
        self.assertEqual(
            Path(EXISTING),
            run.call_args.kwargs["selection"].profile_set,
        )
        return run.call_args.kwargs["selection"]

    def test_profile_set_reaches_each_existing_lifecycle_owner(self):
        for command, action in (("stage-catalog", "sync_metadata"),):
            with self.subTest(command=command):
                self.assert_lifecycle_profile_dispatch(command, action)

    def test_profile_baseline_reaches_each_existing_lifecycle_owner(self):
        for command, action in (("stage-catalog", "sync_metadata"),):
            with self.subTest(command=command):
                forwarded = self.assert_lifecycle_profile_dispatch(
                    command,
                    action,
                    "--profile-baseline-bundle",
                    EXISTING,
                )
                self.assertEqual(
                    Path(EXISTING),
                    forwarded.profile_baseline_bundle,
                )

    def test_profile_baseline_requires_a_set_before_lifecycle_dispatch(self):
        from unittest.mock import patch

        from depositarai.operations import cli
        from depositarai.operations.metadata_sync import stage_catalog

        for command, action in (("stage-catalog", "sync_metadata"),):
            for selection in ([], ["--profile-file", EXISTING]):
                with (
                    self.subTest(command=command, selection=selection),
                    patch.object(stage_catalog, action) as run,
                    redirect_stderr(io.StringIO()),
                ):
                    with self.assertRaises(SystemExit) as caught:
                        cli.main(
                            [
                                command,
                                "--state-root",
                                "/private/state",
                                "--profile-baseline-bundle",
                                EXISTING,
                                *selection,
                            ]
                        )
                    self.assertEqual(2, caught.exception.code)
                    run.assert_not_called()

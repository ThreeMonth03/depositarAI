"""The new API must answer with the version of the release."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from depositarai.operations.deployment.release import (
    commands,
    units,
    verify,
)
from depositarai.operations.deployment.release import run as release
from tests.support.private_files import private_text

from .stand_in_commands import (
    BASELINE,
    MANIFEST,
    OLD,
    REVISION,
    ROUTED,
    SLOT,
    VERSION,
    ReleaseFixture,
    deployment,
)


class VersionTests(ReleaseFixture):
    def test_version_retries_transport_errors_on_first_attempt(self):
        for error in (
            ConnectionRefusedError,
            ConnectionResetError,
            TimeoutError,
        ):
            with self.subTest(error=error):
                _, code, out, err = self.run_release(
                    "helm-first", answers=(error(),)
                )
                self.assertEqual(0, code, err)
                self.assertIn("routed_version_attempts=2\n", out)
                self.assertIn("routed_version_stale_answers=0\n", out)
                self.assertIn(
                    f"routed_version_first_error={error.__name__}\n", out
                )

    def test_version_fails_on_second_attempt_transport_error(self):
        for first_answer, stale, first_error in (
            (BASELINE, 1, "ConnectionResetError"),
            (TimeoutError(), 0, "TimeoutError"),
        ):
            with self.subTest(first_answer=first_answer):
                _, code, out, err = self.run_release(
                    "helm-first",
                    answers=(first_answer, ConnectionResetError()),
                )
                self.assertEqual(1, code)
                self.assertIn("routed version transport", err)
                self.assertIn("routed_version_attempts=2\n", out)
                self.assertIn(f"routed_version_stale_answers={stale}\n", out)
                self.assertIn(
                    f"routed_version_first_error={first_error}\n", out
                )

    def test_version_retries_answers_from_the_incumbent_pod(self):
        stale = (BASELINE, BASELINE)
        _, code, out, err = self.run_release("helm-first", answers=stale)
        self.assertEqual(0, code, err)
        self.assertIn("routed_version_attempts=3", out)
        self.assertIn("routed_version_stale_answers=2", out)
        self.assertIn("routed_version_first_error=none\n", out)

    def test_a_wrong_reply_for_the_same_revision_is_never_stale(self):
        wrong = {**VERSION, "catalog_manifest_sha256": "c" * 64}
        with self.assertRaisesRegex(commands.ReleaseError, "version mismatch"):
            verify._check_reply(wrong, VERSION, REVISION)

    def test_a_good_reply_after_the_deadline_is_too_late(self):
        with (
            patch.object(verify.time, "monotonic", side_effect=[9, 10]),
            patch.object(verify, "read_routed_version", return_value=VERSION),
            self.assertRaisesRegex(commands.ReleaseError, "version budget"),
        ):
            verify._check_version("fixture", "key", VERSION, None, deadline=10)

    def test_an_expired_endpoint_budget_stops_before_the_first_read(self):
        transaction = release.Release("fixture", "fixture", SLOT)
        row = deployment(ROUTED, OLD, slot=SLOT)
        with (
            patch.object(verify.time, "monotonic", return_value=10),
            patch.object(
                transaction, "template_hash", side_effect=AssertionError
            ) as read,
            self.assertRaisesRegex(commands.ReleaseError, "endpoint budget"),
        ):
            transaction.wait_endpoint(row, 10)
        read.assert_not_called()

    def test_a_malformed_release_revision_stops_before_reading_the_key(self):
        row = deployment(ROUTED, OLD, slot=SLOT)
        with (
            patch.dict(os.environ, {"K3S_RELEASE_REVISION": "short"}),
            self.assertRaisesRegex(
                commands.ReleaseError, "routed API revision"
            ),
        ):
            verify._version_plan(row, MANIFEST, Path("fixture"))

    def test_version_http_503_fails_without_retry(self):
        fake, code, out, err = self.run_release("helm-first", answers=(503,))
        self.assertEqual(1, code)
        self.assertIn("routed HTTP 503", err)
        self.assertIn("routed_version_attempts=1", out)
        self.assertIn("routed_version_first_error=routed HTTP 503", out)
        fake.responses[1].read.assert_not_called()
        self.assertEqual(3, len(fake.responses))

    def test_version_mismatch_rolls_back(self):
        for key in VERSION:
            with self.subTest(key=key):
                answer = {**VERSION, key: "c"}
                fake, code, out, err = self.run_release(
                    "helm-first", answers=(answer,)
                )
                self.assertEqual(1, code)
                self.assertIn("routed version mismatch", err)
                self.assertIn("release_rollback=ok", err)
                self.assertIn("routed_version_attempts=1", out)
                self.assertIn("routed_version_stale_answers=0", out)
                self.assertEqual(8, fake.current["version"])

    def test_version_reads_refuse_a_missing_service_or_refresh(self):
        transaction = release.Release("fixture", "fixture", "")
        with (
            patch.object(transaction, "kube", return_value=b""),
            self.assertRaisesRegex(
                commands.ReleaseError, "missing routed API Service"
            ),
        ):
            transaction.routed_service()
        row = deployment(ROUTED, OLD, slot=SLOT)
        with (
            patch.dict(
                os.environ,
                {
                    "K3S_RELEASE_REVISION": REVISION,
                    "XDG_CONFIG_HOME": "/nonexistent",
                },
            ),
            self.assertRaisesRegex(commands.ReleaseError, "is not installed"),
        ):
            verify._version_plan(row, MANIFEST, Path("/nonexistent"))

    def test_install_checks_the_key_of_its_own_site_without_a_timer(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            key = private_text(root / "key", "a" * 64)
            (root / "refresh-settings.json").write_text(
                json.dumps({"api_key": str(key)})
            )
            row = deployment(ROUTED, OLD, slot=SLOT)
            with (
                patch.dict(
                    os.environ,
                    {
                        "K3S_RELEASE_REVISION": REVISION,
                        "SITE_FOLDER_LOCK_FD": "4",
                    },
                ),
                patch.object(verify, "installed_refresh") as timer,
            ):
                selected, _ = verify._version_plan(row, MANIFEST, root)
            timer.assert_not_called()
            self.assertEqual(selected, "a" * 64)

    def test_the_api_key_and_its_settings_have_a_fixed_format(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        key, settings = root / "key", root / "settings.json"
        unit = root / "systemd/user" / units.SERVICE
        unit.parent.mkdir(parents=True)
        unit.write_text(f"[Service]\nExecStart=python x {settings} --last\n")
        environment = {
            "K3S_RELEASE_REVISION": REVISION,
            "XDG_CONFIG_HOME": str(root),
        }

        def read(secret, *, padding=""):
            private_text(key, secret)
            settings.write_text(json.dumps({"api_key": str(key)}) + padding)
            row = deployment(ROUTED, OLD, slot=SLOT)
            return verify._version_plan(row, MANIFEST, root)[0]

        with patch.dict(os.environ, environment):
            self.assertEqual("f" * 64, read("f" * 64 + "\n"))
            for secret in ("f" * 63 + "\n", "f" * 62 + "\r\n", "f" * 66):
                with (
                    self.subTest(secret=secret),
                    self.assertRaises(ValueError),
                ):
                    read(secret)
            with self.assertRaisesRegex(ValueError, "too_large"):
                read("f" * 64, padding=" " * units.MAX_BYTES)

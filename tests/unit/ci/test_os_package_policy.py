"""Exercise the OS package manifest ownership and profile rules."""

import unittest

import pytest

from scripts.ci import install_policy, pin_policy

pytestmark = pytest.mark.integration


class OSPackagePolicyTests(unittest.TestCase):
    def test_only_the_registered_list_owns_package_versions(self):
        owner = pin_policy.OS_PACKAGE_DIR + "bookworm.packages"
        spec = "libc6" + ">=2.36-9+deb12u15"
        manifest = f"[runtime]\n{spec}\n"
        self.assertEqual(list(pin_policy.os_list_errors(owner, manifest)), [])
        self.assertEqual(list(pin_policy.scan(owner, manifest)), [])
        self.assertEqual(
            list(pin_policy.scan("other.packages", manifest)),
            [("os", spec, 2)],
        )

        command = "apt-get " + "install"
        dockerfile = f'RUN {command} "{spec}"'
        self.assertEqual(
            list(pin_policy.scan("Dockerfile", dockerfile)),
            [("os", spec, 1)],
        )
        self.assertEqual(
            len(list(install_policy.scan("Dockerfile", dockerfile))), 1
        )
        self.assertEqual(
            list(
                install_policy.scan(
                    "scripts/ci/install-os-packages.sh", command
                )
            ),
            [],
        )

    def test_runtime_list_rejects_exact_or_duplicate_versions(self):
        owner = pin_policy.OS_PACKAGE_DIR + "bookworm.packages"
        manifest = "[runtime]\nlibc6=2.36\nlibpam0g>=1.5\nlibpam0g>=1.6\n"
        errors = list(pin_policy.os_list_errors(owner, manifest))
        self.assertEqual(len(errors), 2)
        self.assertIn("libc6=2.36", errors[0])
        self.assertIn("libpam0g>=1.6", errors[1])

    def test_ci_list_requires_a_dated_snapshot_and_bootstrap_package(self):
        owner = pin_policy.OS_PACKAGE_DIR + "noble.packages"
        manifest = "[ci]\ngit=1:2.43\n[runtime]\nlogin>=1:4.13\n"
        errors = list(pin_policy.os_list_errors(owner, manifest))
        self.assertEqual(len(errors), 2)
        self.assertIn("snapshot timestamp", errors[0])
        self.assertIn("requires ca-certificates", errors[1])

"""Guard the default HTTPS client context used for metadata downloads."""

import ssl
import sys
import unittest

# This module also runs under unittest in an environment without pytest.
if "pytest" in sys.modules:
    import pytest

    pytestmark = [pytest.mark.image, pytest.mark.dedicated]


class RuntimeTLSDefaultsTests(unittest.TestCase):
    def test_default_client_context_verifies_tls(self):
        context = ssl.create_default_context()
        self.assertGreaterEqual(
            context.minimum_version, ssl.TLSVersion.TLSv1_2
        )
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(context.check_hostname)
